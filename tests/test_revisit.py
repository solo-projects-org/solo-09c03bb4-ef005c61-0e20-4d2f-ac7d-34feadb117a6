"""复访占域分析核心测试:解析校验、判定规则、批次替换、原子性、快照读取。"""

import os
import threading

import pytest

import revisit
from revisit import (
    CANDIDATE_MAP, DEFAULT_TARGET, ROSTER, RevisitStore, judge_visit,
    parse_submission, target_species_sets,
)

HEADER = "样地,样方号,格号,暂定种号,是否查完该格\n"
PLOT_A, PLOT_B = "恢复区甲", "恢复区乙"


@pytest.fixture()
def store(tmp_path):
    path = str(tmp_path / "revisit.db")
    return RevisitStore(path)


def csv_text(lines):
    return HEADER + "\n".join(lines) + "\n"


def done_cells(plot, quadrat, species_by_cell, finished=()):
    """生成一个样方四格的记录:species_by_cell 为 {格号: 暂定种或 ''}。"""
    finished = set(finished or (1, 2, 3, 4))
    return [
        f"{plot},{quadrat},{c},{sp or ''},{'是' if c in finished else '否'}"
        for c, sp in species_by_cell.items()
    ]


# ---------------------------------------------------------------------------
# 解析与校验
# ---------------------------------------------------------------------------

def test_parse_basic_and_empty_species():
    rows = parse_submission(csv_text([
        f"{PLOT_A},Q1,1,油松,是",
        f"{PLOT_A},Q1,2,,是",
        f"{PLOT_A},Q1,3,,否",
    ]))
    assert len(rows) == 3
    assert rows[1]["species"] is None
    assert rows[0]["done"] is True and rows[2]["done"] is False


def test_parse_english_header_and_bool_aliases():
    text = ("plot,quadrat,cell,species,done\n"
            f"{PLOT_A},Q1,1,油松,true\n"
            f"{PLOT_A},Q1,2,,0\n")
    rows = parse_submission(text)
    assert rows[0]["done"] is True and rows[1]["done"] is False


def test_parse_rejects_unknown_quadrat():
    with pytest.raises(ValueError, match="固定样方名册"):
        parse_submission(csv_text([f"{PLOT_A},Q99,1,油松,是"]))


def test_parse_rejects_bad_cell():
    with pytest.raises(ValueError, match="格号"):
        parse_submission(csv_text([f"{PLOT_A},Q1,5,油松,是"]))


def test_parse_rejects_unknown_species():
    with pytest.raises(ValueError, match="候选字典"):
        parse_submission(csv_text([f"{PLOT_A},Q1,1,不存在的种,是"]))


def test_parse_rejects_bad_done_value():
    with pytest.raises(ValueError, match="是否查完"):
        parse_submission(csv_text([f"{PLOT_A},Q1,1,油松,嗯"]))


def test_parse_rejects_missing_column():
    with pytest.raises(ValueError, match="缺少所需列"):
        parse_submission(f"样地,样方号,格号,暂定种号\n{PLOT_A},Q1,1,油松\n")


def test_parse_rejects_empty_file():
    with pytest.raises(ValueError, match="空"):
        parse_submission("")
    with pytest.raises(ValueError, match="空"):
        parse_submission("\n\n")


def test_parse_rejects_conflicting_done_within_file():
    with pytest.raises(ValueError, match="查完状态前后矛盾"):
        parse_submission(csv_text([
            f"{PLOT_A},Q1,1,油松,是",
            f"{PLOT_A},Q1,1,侧柏,否",
        ]))


def test_parse_same_cell_multiple_rows_allowed_when_consistent():
    rows = parse_submission(csv_text([
        f"{PLOT_A},Q1,1,油松,是",
        f"{PLOT_A},Q1,1,侧柏,是",
    ]))
    assert len(rows) == 2 and all(r["done"] for r in rows)


# ---------------------------------------------------------------------------
# 判定规则
# ---------------------------------------------------------------------------

def test_target_sets():
    only, possible = target_species_sets("栓皮栎")
    assert "栓皮栎" in only            # 单候选,恰为目标种
    assert "MS-01" not in only        # 栓皮栎/麻栎,非恰为目标种
    assert "MS-01" in possible        # 但候选含目标种,无法排除
    assert "油松" not in possible


def recs(mapping, done=()):
    done = set(done or (1, 2, 3, 4))
    return [(c, sp or None, c in done) for c, sp in mapping.items()]


def test_judge_one_when_only_target_species_record():
    only, possible = target_species_sets("栓皮栎")
    r = recs({1: "栓皮栎", 2: None, 3: "油松", 4: None})
    assert judge_visit(r, only, possible) == 1


def test_judge_one_even_with_ambiguous_species_also_present():
    # 存在只能鉴为目标种的记录即判 1,即使同方还有无法排除目标种的暂定种
    only, possible = target_species_sets("栓皮栎")
    r = recs({1: "栓皮栎", 2: "MS-01", 3: None, 4: "油松"})
    assert judge_visit(r, only, possible) == 1


def test_judge_zero_when_all_cells_done_and_target_excluded():
    only, possible = target_species_sets("栓皮栎")
    r = recs({1: "油松", 2: "侧柏", 3: None, 4: "侧柏"})
    assert judge_visit(r, only, possible) == 0


def test_judge_blank_when_cells_incomplete():
    only, possible = target_species_sets("栓皮栎")
    r = recs({1: "油松", 2: "侧柏", 3: None, 4: None}, done=(1, 2, 3))
    assert judge_visit(r, only, possible) is None


def test_judge_blank_when_ambiguous_record_cannot_exclude_target():
    only, possible = target_species_sets("栓皮栎")
    r = recs({1: "MS-01", 2: "侧柏", 3: None, 4: "油松"})
    assert judge_visit(r, only, possible) is None


def test_judge_blank_with_no_records():
    only, possible = target_species_sets("栓皮栎")
    assert judge_visit([], only, possible) is None


def test_visits_judged_independently(store):
    # 两次复访分别提交:第 1 次检出目标种;第 2 次格未查全 → 留空
    v1 = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "栓皮栎", 2: None, 3: "油松", 4: "侧柏"})
    ))
    v2 = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "油松", 2: None, 3: "侧柏", 4: None},
                   finished=(1, 2, 3))
    ))
    store.submit_batch("甲队", 1, v1)
    store.submit_batch("甲队", 2, v2)
    values = store.verdict_rows()
    assert values[(PLOT_A, "Q1", 1)] == 1
    assert (PLOT_A, "Q1", 2) not in values  # 格未查全 → 留空


# ---------------------------------------------------------------------------
# 存储:多队合并、重报增量、原子回滚、目标种切换、下载
# ---------------------------------------------------------------------------

def test_default_target_and_empty_download(store):
    assert store.get_target() == DEFAULT_TARGET
    text = store.build_download_csv()
    lines = [ln for ln in text.strip().splitlines()]
    assert lines[0] == "样地,样方号,第1次复访,第2次复访"
    assert len(lines) == 1 + len(ROSTER)
    assert all(lines[i + 1].endswith(",,") for i in range(len(ROSTER)))


def test_multi_team_cells_merge_into_one_verdict(store):
    team_a = parse_submission(csv_text(
        done_cells(PLOT_A, "Q5", {1: "侧柏", 2: None}, finished=(1, 2))
    ))
    team_b = parse_submission(csv_text(
        done_cells(PLOT_A, "Q5", {3: "胡枝子", 4: "铁杆蒿"}, finished=(3, 4))
    ))
    store.submit_batch("甲队", 1, team_a)
    store.submit_batch("乙队", 1, team_b)
    assert store.verdict_rows()[(PLOT_A, "Q5", 1)] == 0
    assert len(store.status()["batches"]) == 2


def test_replace_rejudges_only_union_of_old_and_new_quadrats(store):
    # 甲队初报:Q1=1、Q3 留空(未查全)
    first = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "栓皮栎", 2: None, 3: "油松", 4: "侧柏"})
        + done_cells(PLOT_A, "Q3", {1: "胡枝子", 2: "侧柏", 3: None},
                     finished=(1, 2, 3))
    ))
    info1 = store.submit_batch("甲队", 1, first)
    assert info1["action"] == "submit"
    assert set(map(tuple, info1["affected"])) == {(PLOT_A, "Q1"), (PLOT_A, "Q3")}

    # 乙队让 Q5=0,与甲队无关
    team_b = parse_submission(csv_text(
        done_cells(PLOT_A, "Q5", {1: "侧柏", 2: None, 3: "胡枝子", 4: "铁杆蒿"})
    ))
    store.submit_batch("乙队", 1, team_b)
    before = store.verdict_rows()

    # 甲队换报:新表涉及 Q1、Q3、Q4;旧表涉及 Q1、Q3 → 只重判并集 Q1/Q3/Q4
    second = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "油松", 2: None, 3: "侧柏", 4: "胡枝子"})
        + done_cells(PLOT_A, "Q3", {1: "胡枝子", 2: "侧柏", 3: None, 4: "侧柏"})
        + done_cells(PLOT_A, "Q4", {1: "侧柏", 2: None, 3: "胡枝子", 4: None})
    ))
    info2 = store.submit_batch("甲队", 1, second)
    assert info2["action"] == "replace"
    assert info2["n_rejudged"] == 3
    affected = {tuple(x) for x in info2["affected"]}
    assert affected == {(PLOT_A, "Q1"), (PLOT_A, "Q3"), (PLOT_A, "Q4")}

    after = store.verdict_rows()
    # 换报后:Q1 从 1 变 0;Q3 查全且排除 → 0;Q4 新出现为 0
    assert after[(PLOT_A, "Q1", 1)] == 0
    assert after[(PLOT_A, "Q3", 1)] == 0
    assert after[(PLOT_A, "Q4", 1)] == 0
    # 乙队负责的 Q5 不在并集,结果原样保留
    assert after[(PLOT_A, "Q5", 1)] == before[(PLOT_A, "Q5", 1)] == 0
    # 批次表中同队同次只有一版
    batches = store.status()["batches"]
    assert [b for b in batches if b["team"] == "甲队" and b["visit"] == 1]
    assert sum(1 for b in batches if b["team"] == "甲队") == 1


def test_failed_replace_rolls_back_keeping_old_results(store, monkeypatch):
    first = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "栓皮栎", 2: None, 3: "油松", 4: "侧柏"})
    ))
    store.submit_batch("甲队", 1, first)
    before = store.verdict_rows()
    assert store.status()["events"][0]["action"] == "submit"

    # 让重判阶段抛错:批次写入与判定更新在同一事务,必须整体回滚
    def boom(*_args, **_kwargs):
        raise RuntimeError("模拟重判失败")

    monkeypatch.setattr(revisit, "judge_visit", boom)
    second = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "油松", 2: None, 3: "侧柏", 4: "胡枝子"})
    ))
    with pytest.raises(RuntimeError, match="模拟重判失败"):
        store.submit_batch("甲队", 1, second)
    monkeypatch.undo()

    # 旧批次、旧判定、事件流全部保留
    assert store.verdict_rows() == before
    batches = store.status()["batches"]
    assert len(batches) == 1 and batches[0]["n_rows"] == 4
    assert len(store.status()["events"]) == 1


def test_set_target_rejudges_everything_atomically(store):
    rows = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "栓皮栎", 2: None, 3: "油松", 4: "侧柏"})
    ))
    store.submit_batch("甲队", 1, rows)
    assert store.verdict_rows()[(PLOT_A, "Q1", 1)] == 1

    n = store.set_target("油松")
    assert n == len(ROSTER)
    # 换目标后栓皮栎不再是目标种,四格查全且油松只能鉴为油松 → 仍为 1(检出油松)
    assert store.verdict_rows()[(PLOT_A, "Q1", 1)] == 1

    store.set_target("侧柏")
    # 记录里侧柏与栓皮栎并存,四格查全且侧柏为单候选 → 1
    assert store.verdict_rows()[(PLOT_A, "Q1", 1)] == 1

    store.set_target("狗牙根")  # 本样方记录完全不含狗牙根候选
    assert store.verdict_rows()[(PLOT_A, "Q1", 1)] == 0
    with pytest.raises(ValueError):
        store.set_target("字典外物种")


def test_download_csv_layout_and_blank_cells(store):
    v1 = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "栓皮栎", 2: None, 3: "油松", 4: "侧柏"})
    ))
    v2 = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "油松", 2: None, 3: "侧柏", 4: None},
                   finished=(1, 2, 3))
    ))
    store.submit_batch("甲队", 1, v1)
    store.submit_batch("甲队", 2, v2)
    text = store.build_download_csv()
    assert "﻿" not in text  # StringIO 内容不带 BOM,由响应层/编码处理
    line = next(ln for ln in text.splitlines() if ln.startswith(f"{PLOT_A},Q1,"))
    assert line == f"{PLOT_A},Q1,1,"  # 第1次=1,第2次留空


def test_snapshot_read_during_open_write_transaction(store, tmp_path):
    """写事务未提交时,下载读到的是上一个已提交状态的一致快照。"""
    rows = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "栓皮栎", 2: None, 3: "油松", 4: "侧柏"})
    ))
    store.submit_batch("甲队", 1, rows)
    committed = store.build_download_csv()

    import sqlite3
    writer = sqlite3.connect(store.path, timeout=30)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("BEGIN IMMEDIATE")
    writer.execute(
        "INSERT INTO batch(team, visit, n_rows) VALUES ('丙队', 1, 1)"
    )
    seen = {}

    def reader():
        # 不加入写事务:独立连接的只读查询应看到旧快照且不被阻塞
        seen["text"] = store.build_download_csv()

    t = threading.Thread(target=reader)
    t.start()
    t.join(timeout=10)
    assert not t.is_alive()
    assert seen["text"] == committed
    writer.rollback()
    writer.close()


def test_status_event_log_records_replace(store):
    first = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "栓皮栎", 2: None, 3: "油松", 4: "侧柏"})
    ))
    store.submit_batch("甲队", 1, first)
    second = parse_submission(csv_text(
        done_cells(PLOT_A, "Q1", {1: "油松", 2: None, 3: "侧柏", 4: "胡枝子"})
    ))
    store.submit_batch("甲队", 1, second)
    events = store.status()["events"]
    assert events[0]["action"] == "replace"
    assert events[1]["action"] == "submit"


def test_submit_validation(store):
    with pytest.raises(ValueError, match="队名"):
        store.submit_batch("  ", 1, [{"plot": PLOT_A, "quadrat": "Q1",
                                      "cell": 1, "species": None, "done": True}])
    with pytest.raises(ValueError, match="复访次"):
        store.submit_batch("甲队", 3, [])
