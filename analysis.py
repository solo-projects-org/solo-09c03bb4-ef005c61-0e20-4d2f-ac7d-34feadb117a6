"""林地恢复调查:两片样地植物丰富度比较的核心计算逻辑(与 Web 层无关)。

输入:
  1) 记录表 CSV:每行一条 "样地, 样方号, 暂定种号" 记录;空样方也列一行(暂定种号留空)。
  2) 候选表 CSV:每行一条 "暂定种号, 候选物种";一个暂定种的每个候选各占一行。

约束(违反即判定资料有误,当次不给结论):
  * 记录表中恰好两片样地;
  * 每片样地至多 20 个样方;
  * 至多 8 个暂定种有多个候选;
  * 每个暂定种至多 3 个候选。

计算:
  同一暂定种的所有记录统一定为其中一个候选;同一物种在同一样方只计一次。
  从一片有 n 个样方的样地中等概率、不放回地抽 k 个样方,检出物种数的期望为
      E(k) = Σ_s ( 1 - C(n - c_s, k) / C(n, k) )
  其中 c_s 为物种 s 出现的样方数(稀有化曲线/物种累积曲线的期望)。
  枚举全部合法鉴定(至多 3^8 = 6561 套),对每个抽样量 k 用整数精确比较两地期望,
  逐档给出 "某片始终更丰富 / 始终持平 / 结论随鉴定而变" 的判定;
  结论有变时,保留两套导致不同排序的鉴定作为证据。
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from itertools import product
from math import comb

MAX_QUADRATS_PER_PLOT = 20
MAX_AMBIGUOUS_SPECIES = 8
MAX_CANDIDATES_PER_SPECIES = 3

# 表头别名(大小写不敏感,支持中英文)
PLOT_ALIASES = {"plot", "site", "样地", "样地号", "样地名称"}
QUADRAT_ALIASES = {"quadrat", "quadrat_id", "样方", "样方号", "样方编号"}
SPECIES_ALIASES = {"species", "morphospecies", "taxon", "暂定种", "暂定种号", "暂定种编号"}
CANDIDATE_ALIASES = {"candidate", "candidate_species", "候选", "候选种", "候选物种"}


# ---------------------------------------------------------------------------
# CSV 解析
# ---------------------------------------------------------------------------

def _norm(text):
    return (text or "").strip().lower()


def _resolve_column(header, aliases, label, errors):
    matches = [i for i, name in enumerate(header) if _norm(name) in aliases]
    if not matches:
        errors.append(
            f"{label}缺少所需列:可接受的表头为 {' / '.join(sorted(aliases))};"
            f"实际表头为 {header}。"
        )
        return None
    if len(matches) > 1:
        errors.append(f"{label}表头中有多个列匹配同一字段:{[header[i] for i in matches]}。")
        return None
    return matches[0]


def _read_csv(text, label, errors):
    if text is None:
        errors.append(f"未收到{label}。")
        return None
    try:
        rows = [row for row in csv.reader(io.StringIO(text))
                if any(cell.strip() for cell in row)]
    except csv.Error as exc:
        errors.append(f"{label}不是合法的 CSV:{exc}。")
        return None
    if not rows:
        errors.append(f"{label}为空。")
        return None
    return rows


def parse_records(text, errors):
    """解析记录表,返回 [(plot, quadrat, species|None), ...];species 为 None 表示空样方占位行。"""
    rows = _read_csv(text, "记录表", errors)
    if rows is None:
        return None
    header = rows[0]
    i_plot = _resolve_column(header, PLOT_ALIASES, "记录表", errors)
    i_quad = _resolve_column(header, QUADRAT_ALIASES, "记录表", errors)
    i_sp = _resolve_column(header, SPECIES_ALIASES, "记录表", errors)
    if errors:
        return None

    def cell(row, i):
        return row[i].strip() if i < len(row) else ""

    records = []
    for lineno, row in enumerate(rows[1:], start=2):
        plot, quadrat, species = cell(row, i_plot), cell(row, i_quad), cell(row, i_sp)
        if not plot or not quadrat:
            errors.append(f"记录表第 {lineno} 行:样地或样方号为空。")
            continue
        records.append((plot, quadrat, species or None))
    return records


def parse_candidates(text, errors, warnings):
    """解析候选表,返回 {暂定种号: [候选物种, ...]}(保持出现顺序、去重)。"""
    rows = _read_csv(text, "候选表", errors)
    if rows is None:
        return None
    header = rows[0]
    i_sp = _resolve_column(header, SPECIES_ALIASES, "候选表", errors)
    i_cand = _resolve_column(header, CANDIDATE_ALIASES, "候选表", errors)
    if errors:
        return None

    def cell(row, i):
        return row[i].strip() if i < len(row) else ""

    cand_map = {}
    for lineno, row in enumerate(rows[1:], start=2):
        sp, cand = cell(row, i_sp), cell(row, i_cand)
        if not sp:
            errors.append(f"候选表第 {lineno} 行:暂定种号为空。")
            continue
        if not cand:
            warnings.append(f"候选表第 {lineno} 行:暂定种「{sp}」的候选物种为空,已忽略该行。")
            continue
        lst = cand_map.setdefault(sp, [])
        if cand not in lst:
            lst.append(cand)
    return cand_map


# ---------------------------------------------------------------------------
# 期望物种数
# ---------------------------------------------------------------------------

def expected_detected(counts, n, k):
    """精确期望:counts 为各物种出现的样方数,n 为样方总数,k 为抽样量。返回 Fraction。"""
    from fractions import Fraction
    total = comb(n, k)
    return Fraction(sum(total - comb(n - c, k) for c in counts), total)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_analysis(records_text, candidates_text):
    """执行完整分析。返回 dict:
      errors   : 资料问题列表(非空时当次不给结论)
      warnings : 非致命问题列表
      summary  : 数据概要
      rows     : 每个抽样量 k 的比较结果
    """
    errors, warnings = [], []
    records = parse_records(records_text, errors)
    cand_map = parse_candidates(candidates_text, errors, warnings)
    if errors:
        return {"errors": errors, "warnings": warnings}

    # 样地 -> 样方号 -> 暂定种集合(同一暂定种在同一样方重复记录只计一次)
    plots, plot_order = {}, []
    records_per_plot = Counter()
    for plot, quadrat, species in records:
        if plot not in plots:
            plots[plot] = {}
            plot_order.append(plot)
        quad_set = plots[plot].setdefault(quadrat, set())
        if species is not None:
            quad_set.add(species)
        records_per_plot[plot] += 1

    if len(plot_order) != 2:
        errors.append(
            f"记录表中应恰好包含两片样地,实际为 {len(plot_order)} 片:{plot_order or '无'}。"
        )
    for name in plot_order:
        if len(plots[name]) > MAX_QUADRATS_PER_PLOT:
            errors.append(
                f"样地「{name}」有 {len(plots[name])} 个样方,超过上限 {MAX_QUADRATS_PER_PLOT}。"
            )

    used_species = sorted({s for quads in plots.values() for qs in quads.values() for s in qs})
    used_set = set(used_species)
    for sp in used_species:
        if not cand_map.get(sp):
            errors.append(f"暂定种「{sp}」在候选表中没有任何候选物种。")
    for sp in sorted(cand_map):
        if sp not in used_set:
            warnings.append(f"候选表中的暂定种「{sp}」未出现在记录表中,已忽略。")
        elif len(cand_map[sp]) > MAX_CANDIDATES_PER_SPECIES:
            errors.append(
                f"暂定种「{sp}」有 {len(cand_map[sp])} 个候选,超过上限 {MAX_CANDIDATES_PER_SPECIES}。"
            )

    ambiguous = [sp for sp in used_species if len(cand_map.get(sp, [])) > 1]
    if len(ambiguous) > MAX_AMBIGUOUS_SPECIES:
        errors.append(
            f"有 {len(ambiguous)} 个暂定种存在多个候选,超过上限 {MAX_AMBIGUOUS_SPECIES}。"
        )
    if errors:
        return {"errors": errors, "warnings": warnings}

    # ------------------------------------------------------------------
    # 枚举所有合法鉴定,逐抽样量精确比较
    # ------------------------------------------------------------------
    determined = {sp: cand_map[sp][0] for sp in used_species if len(cand_map[sp]) == 1}
    cand_lists = [cand_map[sp] for sp in ambiguous]
    n_combos = 1
    for lst in cand_lists:
        n_combos *= len(lst)

    name_a, name_b = plot_order
    quad_lists = {name: list(plots[name].values()) for name in plot_order}
    n_a, n_b = len(quad_lists[name_a]), len(quad_lists[name_b])
    k_max = min(n_a, n_b)

    # 对每片样地预计算 T[c][k] = C(n,k) - C(n-c,k),把期望分子化为整数加权和
    tables = {}
    for n in {n_a, n_b}:
        cn = [comb(n, k) for k in range(k_max + 1)]
        tbl = [[0] * (k_max + 1) for _ in range(n + 1)]
        for c in range(n + 1):
            for k in range(1, k_max + 1):
                tbl[c][k] = cn[k] - comb(n - c, k)
        tables[n] = (cn, tbl)
    combs_a, _ = tables[n_a]
    combs_b, _ = tables[n_b]

    stats = {
        k: {"signs": {}, "min_a": float("inf"), "max_a": float("-inf"),
            "min_b": float("inf"), "max_b": float("-inf")}
        for k in range(1, k_max + 1)
    }

    for combo in product(*cand_lists):
        resolved = dict(determined)
        resolved.update(zip(ambiguous, combo))
        nums = {}
        for name in (name_a, name_b):
            counts = Counter()
            for quad_set in quad_lists[name]:
                # 鉴定后同一物种在同一样方只计一次
                for sp in {resolved[s] for s in quad_set}:
                    counts[sp] += 1
            mult = Counter(counts.values())  # c -> 出现 c 个样方的物种数
            _, tbl = tables[len(quad_lists[name])]
            nums[name] = [0] + [
                sum(m * tbl[c][k] for c, m in mult.items())
                for k in range(1, k_max + 1)
            ]
        for k in range(1, k_max + 1):
            # 精确比较 E_a = nums_a/C(n_a,k) 与 E_b = nums_b/C(n_b,k)
            lhs = nums[name_a][k] * combs_b[k]
            rhs = nums[name_b][k] * combs_a[k]
            sign = (lhs > rhs) - (lhs < rhs)
            st = stats[k]
            e_a = nums[name_a][k] / combs_a[k]
            e_b = nums[name_b][k] / combs_b[k]
            if sign not in st["signs"]:
                st["signs"][sign] = {"combo": combo, "e_a": e_a, "e_b": e_b}
            st["min_a"] = min(st["min_a"], e_a)
            st["max_a"] = max(st["max_a"], e_a)
            st["min_b"] = min(st["min_b"], e_b)
            st["max_b"] = max(st["max_b"], e_b)

    rows = []
    for k in range(1, k_max + 1):
        st = stats[k]
        sign_set = set(st["signs"])
        if sign_set == {1}:
            verdict = "a_richer"
        elif sign_set == {-1}:
            verdict = "b_richer"
        elif sign_set == {0}:
            verdict = "tie"
        else:
            verdict = "varies"
        examples = []
        if verdict == "varies":
            picked = []
            for s in (1, -1, 0):  # 优先展示两种相反排序
                if s in sign_set:
                    picked.append(s)
                if len(picked) == 2:
                    break
            for s in picked:
                info = st["signs"][s]
                examples.append({
                    "sign": s,
                    "identification": dict(zip(ambiguous, info["combo"])),
                    "e_a": info["e_a"],
                    "e_b": info["e_b"],
                })
        rows.append({
            "k": k,
            "verdict": verdict,
            "min_a": st["min_a"], "max_a": st["max_a"],
            "min_b": st["min_b"], "max_b": st["max_b"],
            "examples": examples,
        })

    summary = {
        "plot_a": name_a,
        "plot_b": name_b,
        "plots": [
            {
                "name": name,
                "n_quadrats": len(quad_lists[name]),
                "n_empty": sum(1 for qs in quad_lists[name] if not qs),
                "n_records": records_per_plot[name],
                "n_tentative": len({s for qs in quad_lists[name] for s in qs}),
            }
            for name in plot_order
        ],
        "ambiguous": [{"species": sp, "candidates": cand_map[sp]} for sp in ambiguous],
        "n_determined": len(determined),
        "n_combos": n_combos,
        "k_max": k_max,
    }
    return {"errors": [], "warnings": warnings, "summary": summary, "rows": rows}
