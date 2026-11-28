"""复访占域分析:目标物种在第 1/2 次复访中的样方级判定(核心逻辑与 SQLite 存储)。

固定输入(项目内置,不接受页面替换):
  * 样方名册:sample_data/records.csv(样地、样方号;每个样方固定分四格);
  * 候选字典:sample_data/candidates.csv(暂定种号 -> 候选物种)。

调查队按「队名 + 复访次(1 或 2)」上传格级 CSV,列:
  样地, 样方号, 格号, 暂定种号, 是否查完该格
无植物记录的格暂定种号留空,但「是否查完该格」仍须填写。

判定(每个样方、每次复访独立):
  1 —— 该次存在记录,且其暂定种只能鉴定为目标种(候选集合恰为 {目标种});
  0 —— 四格全部查完,且该次全部记录的暂定种候选均不含目标种(目标种被排除);
  空 —— 其余情形(格未查全,或存在无法排除目标种的暂定种)。
同次四格可由不同队的记录合并判定;每队每次只保留最新一版整表,重报仅重判新旧表
涉及样方的并集。所有写操作在单个事务内完成,失败则整批回滚、原结果保留。
"""

from __future__ import annotations

import csv
import io
import os
import sqlite3

from analysis import parse_candidates, parse_records

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SAMPLE_DIR = os.path.join(BASE_DIR, "sample_data")
FIXED_RECORDS = "records.csv"
FIXED_CANDIDATES = "candidates.csv"
CELLS_PER_QUADRAT = 4
VISITS = (1, 2)

# 上传 CSV 的表头别名(大小写不敏感,支持中英文)
PLOT_ALIASES = {"plot", "site", "样地", "样地号", "样地名称"}
QUADRAT_ALIASES = {"quadrat", "quadrat_id", "样方", "样方号", "样方编号"}
CELL_ALIASES = {"cell", "cell_id", "subquadrat", "格", "格号", "小区", "小区号"}
SPECIES_ALIASES = {"species", "morphospecies", "taxon", "暂定种", "暂定种号", "暂定种编号"}
DONE_ALIASES = {"done", "finished", "completed", "surveyed", "是否查完", "是否查完该格", "查完", "完成"}

DONE_TRUE = {"1", "是", "y", "yes", "true", "t", "查完", "已查完", "完成"}
DONE_FALSE = {"0", "否", "n", "no", "false", "f", "未查完", "没查完", "未完成"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS config (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batch (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    team       TEXT NOT NULL,
    visit      INTEGER NOT NULL CHECK (visit IN (1, 2)),
    n_rows     INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_batch_team_visit ON batch(team, visit);
CREATE TABLE IF NOT EXISTS cell_record (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES batch(id) ON DELETE CASCADE,
    plot     TEXT NOT NULL,
    quadrat  TEXT NOT NULL,
    cell     INTEGER NOT NULL CHECK (cell BETWEEN 1 AND 4),
    species  TEXT,
    done     INTEGER NOT NULL CHECK (done IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_record_batch ON cell_record(batch_id);
CREATE INDEX IF NOT EXISTS idx_record_quadrat ON cell_record(plot, quadrat);
CREATE TABLE IF NOT EXISTS verdict (
    plot    TEXT NOT NULL,
    quadrat TEXT NOT NULL,
    visit   INTEGER NOT NULL CHECK (visit IN (1, 2)),
    value   INTEGER NOT NULL CHECK (value IN (0, 1)),
    PRIMARY KEY (plot, quadrat, visit)
);
CREATE TABLE IF NOT EXISTS batch_event (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    team       TEXT NOT NULL,
    visit      INTEGER NOT NULL CHECK (visit IN (1, 2)),
    action     TEXT NOT NULL,
    n_rows     INTEGER NOT NULL,
    n_rejudged INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


# ---------------------------------------------------------------------------
# 固定名册与候选字典(只从内置样例加载)
# ---------------------------------------------------------------------------

def _load_fixtures():
    """加载内置样方名册与候选字典,返回 (roster, roster_set, cand_map, targets)。"""
    with open(os.path.join(SAMPLE_DIR, FIXED_RECORDS), encoding="utf-8-sig") as fh:
        records_text = fh.read()
    with open(os.path.join(SAMPLE_DIR, FIXED_CANDIDATES), encoding="utf-8-sig") as fh:
        candidates_text = fh.read()
    errors, warnings = [], []
    records = parse_records(records_text, errors)
    cand_map = parse_candidates(candidates_text, errors, warnings)
    if errors:
        raise RuntimeError("内置名册/候选字典无法加载:" + "；".join(errors))

    roster, seen = [], set()
    for plot, quadrat, _species in records:
        if (plot, quadrat) not in seen:
            seen.add((plot, quadrat))
            roster.append((plot, quadrat))
    targets = sorted({cand for cands in cand_map.values() for cand in cands})
    if not targets:
        raise RuntimeError("候选字典中没有任何候选物种,无法选择目标种。")
    return roster, seen, cand_map, targets


ROSTER, ROSTER_SET, CANDIDATE_MAP, TARGETS = _load_fixtures()
# 内置样例与试传流程均围绕「栓皮栎」设计,固定为默认目标种
DEFAULT_TARGET = "栓皮栎" if "栓皮栎" in TARGETS else TARGETS[0]


# ---------------------------------------------------------------------------
# 上传 CSV 解析与校验
# ---------------------------------------------------------------------------

def _norm(text):
    # 去掉首尾及内部空白,兼容 GB18030 文件中「样地, 样方号」这类带空格表头
    return "".join((text or "").split()).lower()


def _resolve_column(header, aliases, label, errors):
    matches = [i for i, name in enumerate(header) if _norm(name) in aliases]
    if not matches:
        errors.append(
            f"{label}缺少所需列:可接受的表头为 {' / '.join(sorted(aliases))};实际表头为 {header}。"
        )
        return None
    if len(matches) > 1:
        errors.append(f"{label}表头中有多个列匹配同一字段:{[header[i] for i in matches]}。")
        return None
    return matches[0]


def parse_submission(text):
    """解析一队一次复访的格级 CSV。

    返回 [{plot, quadrat, cell, species(None 表示无植物), done(bool)}, ...];
    任何资料问题都收集到 errors 中(返回 None)。
    """
    errors = []
    if text is None or not text.strip():
        raise ValueError("上传的 CSV 为空。")
    try:
        rows = [row for row in csv.reader(io.StringIO(text))
                if any(cell.strip() for cell in row)]
    except csv.Error as exc:
        raise ValueError(f"上传文件不是合法的 CSV:{exc}。") from exc
    if not rows:
        raise ValueError("上传的 CSV 为空。")

    header = rows[0]
    i_plot = _resolve_column(header, PLOT_ALIASES, "上传表", errors)
    i_quad = _resolve_column(header, QUADRAT_ALIASES, "上传表", errors)
    i_cell = _resolve_column(header, CELL_ALIASES, "上传表", errors)
    i_sp = _resolve_column(header, SPECIES_ALIASES, "上传表", errors)
    i_done = _resolve_column(header, DONE_ALIASES, "上传表", errors)
    if errors:
        raise ValueError("；".join(errors))

    def cell(row, i):
        return row[i].strip() if i < len(row) else ""

    parsed, cell_done = [], {}
    for lineno, row in enumerate(rows[1:], start=2):
        plot, quadrat = cell(row, i_plot), cell(row, i_quad)
        cell_no, species, done_raw = cell(row, i_cell), cell(row, i_sp), cell(row, i_done)
        if not plot or not quadrat:
            errors.append(f"第 {lineno} 行:样地或样方号为空。")
            continue
        if (plot, quadrat) not in ROSTER_SET:
            errors.append(f"第 {lineno} 行:样方「{plot} / {quadrat}」不在固定样方名册中。")
            continue
        if not cell_no.isdigit() or not (1 <= int(cell_no) <= CELLS_PER_QUADRAT):
            errors.append(
                f"第 {lineno} 行:格号「{cell_no}」无效,应为 1~{CELLS_PER_QUADRAT}。"
            )
            continue
        cell_no = int(cell_no)
        if species and species not in CANDIDATE_MAP:
            errors.append(f"第 {lineno} 行:暂定种「{species}」不在候选字典中。")
            continue
        done_key = done_raw.lower()
        if done_key in DONE_TRUE:
            done = True
        elif done_key in DONE_FALSE:
            done = False
        else:
            errors.append(
                f"第 {lineno} 行:「是否查完该格」的值「{done_raw}」无法识别"
                f"(可填 是/否、1/0、true/false)。"
            )
            continue
        key = (plot, quadrat, cell_no)
        if key in cell_done and cell_done[key] != done:
            errors.append(
                f"第 {lineno} 行:格「{plot} / {quadrat} / 第{cell_no}格」"
                f"的查完状态前后矛盾(同一文件中须一致)。"
            )
            continue
        cell_done[key] = done
        parsed.append({
            "plot": plot, "quadrat": quadrat, "cell": cell_no,
            "species": species or None, "done": done,
        })

    if errors:
        raise ValueError("；".join(errors))
    if not parsed:
        raise ValueError("上传的 CSV 没有任何有效数据行。")
    return parsed


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------

def target_species_sets(target):
    """返回 (only_set, possible_set):
    only_set     —— 候选集合恰为 {目标种} 的暂定种(出现即判定为目标种);
    possible_set —— 候选中包含目标种的暂定种(出现即无法排除目标种)。
    """
    only_set, possible_set = set(), set()
    for sp, cands in CANDIDATE_MAP.items():
        cand_set = set(cands)
        if target in cand_set:
            possible_set.add(sp)
            if cand_set == {target}:
                only_set.add(sp)
    return only_set, possible_set


def judge_visit(records, only_set, possible_set):
    """对一个样方一次复访的全部格记录判定占域值。

    records: [(cell, species|None, done_bool), ...](可含多队记录)。
    返回 1 / 0 / None(留空)。
    """
    if any(species is not None and species in only_set
           for _cell, species, _done in records):
        return 1
    done_cells = {cell for cell, _sp, done in records if done}
    all_excluded = all(
        species is None or species not in possible_set
        for _cell, species, _done in records
    )
    if len(done_cells) == CELLS_PER_QUADRAT and all_excluded:
        return 0
    return None


# ---------------------------------------------------------------------------
# SQLite 存储:批次、格记录、判定与事件
# ---------------------------------------------------------------------------

class RevisitStore:
    """所有写操作单事务原子提交;下载基于单条只读查询的一致快照。"""

    def __init__(self, path):
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _init_db(self):
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            row = conn.execute("SELECT value FROM config WHERE key='target'").fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO config(key, value) VALUES ('target', ?)",
                    (DEFAULT_TARGET,),
                )

    # -- 读取 ---------------------------------------------------------------

    def get_target(self):
        with self._connect() as conn:
            return conn.execute("SELECT value FROM config WHERE key='target'").fetchone()[0]

    def _recompute(self, conn, quadrats):
        """在给定连接/事务内,重算所给样方两次复访的判定。返回处理的样方数。"""
        target = conn.execute("SELECT value FROM config WHERE key='target'").fetchone()[0]
        only_set, possible_set = target_species_sets(target)
        for plot, quadrat in quadrats:
            for visit in VISITS:
                recs = conn.execute(
                    "SELECT cr.cell, cr.species, cr.done "
                    "FROM cell_record cr JOIN batch b ON b.id = cr.batch_id "
                    "WHERE cr.plot = ? AND cr.quadrat = ? AND b.visit = ?",
                    (plot, quadrat, visit),
                ).fetchall()
                value = judge_visit(recs, only_set, possible_set)
                if value is None:
                    conn.execute(
                        "DELETE FROM verdict WHERE plot=? AND quadrat=? AND visit=?",
                        (plot, quadrat, visit),
                    )
                else:
                    conn.execute(
                        "INSERT INTO verdict(plot, quadrat, visit, value) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(plot, quadrat, visit) "
                        "DO UPDATE SET value=excluded.value",
                        (plot, quadrat, visit, value),
                    )
        return len(quadrats)

    def submit_batch(self, team, visit, rows):
        """替换某队某次复访的整表,并重判新旧表涉及样方的并集。

        全部步骤在一个事务内:任何异常都回滚,既有批次与判定保持不变。
        返回 dict(action, n_rows, n_rejudged, affected)。
        """
        team = (team or "").strip()
        if not team:
            raise ValueError("队名不能为空。")
        if len(team) > 50:
            raise ValueError("队名最长 50 个字符。")
        if visit not in VISITS:
            raise ValueError("复访次只能是 1 或 2。")
        if not rows:
            raise ValueError("没有可写入的格记录。")

        conn = self._connect()
        try:
            old = conn.execute(
                "SELECT id FROM batch WHERE team=? AND visit=?", (team, visit)
            ).fetchone()
            old_quads = set()
            if old is not None:
                old_quads = {
                    (r[0], r[1])
                    for r in conn.execute(
                        "SELECT DISTINCT plot, quadrat FROM cell_record WHERE batch_id=?",
                        (old[0],),
                    )
                }
                conn.execute("DELETE FROM cell_record WHERE batch_id=?", (old[0],))
                conn.execute("DELETE FROM batch WHERE id=?", (old[0],))

            cur = conn.execute(
                "INSERT INTO batch(team, visit, n_rows) VALUES (?, ?, ?)",
                (team, visit, len(rows)),
            )
            batch_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO cell_record(batch_id, plot, quadrat, cell, species, done) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (batch_id, r["plot"], r["quadrat"], r["cell"], r["species"],
                     1 if r["done"] else 0)
                    for r in rows
                ],
            )
            new_quads = {(r["plot"], r["quadrat"]) for r in rows}
            affected = sorted(old_quads | new_quads)
            n_rejudged = self._recompute(conn, affected)
            conn.execute(
                "INSERT INTO batch_event(team, visit, action, n_rows, n_rejudged) "
                "VALUES (?, ?, ?, ?, ?)",
                (team, visit, "replace" if old is not None else "submit",
                 len(rows), n_rejudged),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "action": "replace" if old is not None else "submit",
            "n_rows": len(rows),
            "n_rejudged": n_rejudged,
            "affected": affected,
        }

    def set_target(self, target):
        """切换目标种:配置与全部样方两次复访的判定在同一事务内生效。"""
        if target not in TARGETS:
            raise ValueError(f"目标种「{target}」不在候选字典中。")
        conn = self._connect()
        try:
            conn.execute("UPDATE config SET value=? WHERE key='target'", (target,))
            n_rejudged = self._recompute(conn, list(ROSTER))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return n_rejudged

    def verdict_rows(self):
        """单条只读查询取得全部判定的一致快照,返回 {(plot,quadrat,visit): value}。"""
        conn = self._connect()
        try:
            found = conn.execute(
                "SELECT plot, quadrat, visit, value FROM verdict"
            ).fetchall()
        finally:
            conn.close()
        return {(plot, quadrat, visit): value for plot, quadrat, visit, value in found}

    def build_download_csv(self):
        """每个样方一行、两次复访各一列;留空单元格输出为空串。UTF-8-BOM 文本。"""
        values = self.verdict_rows()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["样地", "样方号", "第1次复访", "第2次复访"])
        for plot, quadrat in ROSTER:
            writer.writerow([
                plot, quadrat,
                values.get((plot, quadrat, 1), ""),
                values.get((plot, quadrat, 2), ""),
            ])
        return buf.getvalue()

    def status(self):
        """页面状态:当前批次、事件流、判定计数。"""
        with self._connect() as conn:
            target = conn.execute(
                "SELECT value FROM config WHERE key='target'"
            ).fetchone()[0]
            batches = conn.execute(
                "SELECT team, visit, n_rows, created_at FROM batch "
                "ORDER BY created_at, team, visit"
            ).fetchall()
            events = conn.execute(
                "SELECT team, visit, action, n_rows, n_rejudged, created_at "
                "FROM batch_event ORDER BY id DESC LIMIT 20"
            ).fetchall()
            counts = {
                (r[0], r[1]): r[2]
                for r in conn.execute(
                    "SELECT visit, value, COUNT(*) FROM verdict GROUP BY visit, value"
                )
            }
        return {
            "target": target,
            "batches": [
                {"team": t, "visit": v, "n_rows": n, "created_at": ts}
                for t, v, n, ts in batches
            ],
            "events": [
                {"team": t, "visit": v, "action": a, "n_rows": n,
                 "n_rejudged": nr, "created_at": ts}
                for t, v, a, n, nr, ts in events
            ],
            "summary": [
                {
                    "visit": v,
                    "n_one": counts.get((v, 1), 0),
                    "n_zero": counts.get((v, 0), 0),
                    "n_blank": len(ROSTER) - counts.get((v, 1), 0)
                    - counts.get((v, 0), 0),
                }
                for v in VISITS
            ],
        }
