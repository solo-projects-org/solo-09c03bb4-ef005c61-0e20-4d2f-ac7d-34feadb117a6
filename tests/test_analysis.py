"""核心逻辑测试:期望公式、逐档判定、鉴定示例、数据校验。"""

import itertools
import os
from fractions import Fraction

import pytest

from analysis import expected_detected, run_analysis

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE_DIR = os.path.join(BASE_DIR, "sample_data")


def make_records(rows):
    lines = ["plot,quadrat,species"]
    for plot, quadrat, species in rows:
        lines.append(f"{plot},{quadrat},{species or ''}")
    return "\n".join(lines)


def make_candidates(mapping):
    lines = ["species,candidate"]
    for sp, cands in mapping.items():
        for c in cands:
            lines.append(f"{sp},{c}")
    return "\n".join(lines)


def verdicts(result):
    return [row["verdict"] for row in result["rows"]]


# ---------------------------------------------------------------------------
# 期望公式与暴力枚举对照
# ---------------------------------------------------------------------------

def test_expected_detected_matches_bruteforce():
    quadrats = [{"a", "b"}, {"b", "c"}, {"a"}, set()]
    n = len(quadrats)
    counts = {}
    for qs in quadrats:
        for s in qs:
            counts[s] = counts.get(s, 0) + 1
    for k in range(1, n + 1):
        total, rich = 0, 0
        for subset in itertools.combinations(range(n), k):
            total += 1
            rich += len(set().union(*(quadrats[i] for i in subset)))
        brute = Fraction(rich, total)
        assert expected_detected(list(counts.values()), n, k) == brute


# ---------------------------------------------------------------------------
# 内置样例:结论与手工核算值一致
# ---------------------------------------------------------------------------

def load_sample():
    with open(os.path.join(SAMPLE_DIR, "records.csv"), encoding="utf-8") as fh:
        records = fh.read()
    with open(os.path.join(SAMPLE_DIR, "candidates.csv"), encoding="utf-8") as fh:
        candidates = fh.read()
    return records, candidates


def test_sample_verdicts_and_values():
    result = run_analysis(*load_sample())
    assert result["errors"] == []
    s = result["summary"]
    assert (s["plot_a"], s["plot_b"]) == ("恢复区甲", "恢复区乙")
    assert s["k_max"] == 6
    assert s["n_combos"] == 12  # 2 × 2 × 3
    assert [p["n_quadrats"] for p in s["plots"]] == [6, 8]
    assert [p["n_empty"] for p in s["plots"]] == [0, 1]

    assert verdicts(result) == ["a_richer"] * 4 + ["varies"] * 2

    rows = result["rows"]
    # k=1:甲恒为 10/6,乙恒为 1
    assert rows[0]["min_a"] == rows[0]["max_a"] == pytest.approx(10 / 6)
    assert rows[0]["min_b"] == rows[0]["max_b"] == pytest.approx(1.0)
    # k=4:甲最低 3.6 仍高于乙最高 3.5714…
    assert rows[3]["min_a"] == pytest.approx(3.6)
    assert rows[3]["max_b"] == pytest.approx(3.571428, abs=1e-5)
    # k=5、6:结论随鉴定而变,两套示例鉴定须给出相反排序
    for row in rows[4:]:
        signs = {ex["sign"] for ex in row["examples"]}
        assert signs == {1, -1}
        assert len(row["examples"]) == 2
    # k=5 两套鉴定的具体期望(手工核算);枚举顺序下首个 +1 为(栓皮栎, 荆条)
    ex = {ex["sign"]: ex for ex in rows[4]["examples"]}
    assert ex[-1]["e_a"] == pytest.approx(3.833333, abs=1e-5)  # MS-01→栓皮栎
    assert ex[-1]["e_b"] == pytest.approx(4.285714, abs=1e-5)  # MS-02→黄荆
    assert ex[1]["e_a"] == pytest.approx(3.833333, abs=1e-5)   # MS-01→栓皮栎
    assert ex[1]["e_b"] == pytest.approx(3.75)                 # MS-02→荆条
    # 示例鉴定应覆盖全部多候选暂定种
    for ex_row in rows[4]["examples"]:
        assert set(ex_row["identification"]) == {"MS-01", "MS-02", "MS-03"}


# ---------------------------------------------------------------------------
# 简单情形
# ---------------------------------------------------------------------------

def test_tie_when_plots_identical():
    records = make_records([
        ("甲", "Q1", "sp1"), ("甲", "Q2", "sp2"),
        ("乙", "Q1", "sp1"), ("乙", "Q2", "sp2"),
    ])
    candidates = make_candidates({"sp1": ["甲种"], "sp2": ["乙种"]})
    result = run_analysis(records, candidates)
    assert result["errors"] == []
    assert verdicts(result) == ["tie", "tie"]


def test_richer_plot_with_empty_quadrats():
    # 乙全是空样方,期望恒为 0
    records = make_records([
        ("甲", "Q1", "sp1"), ("甲", "Q2", None),
        ("乙", "Q1", None), ("乙", "Q2", None),
    ])
    candidates = make_candidates({"sp1": ["某物种"]})
    result = run_analysis(records, candidates)
    assert result["errors"] == []
    assert verdicts(result) == ["a_richer", "a_richer"]
    assert result["rows"][0]["min_b"] == result["rows"][0]["max_b"] == 0.0


def test_same_species_counted_once_per_quadrat():
    # 两个暂定种定为同一物种后,在同一样方只计一次
    records = make_records([
        ("甲", "Q1", "sp1"), ("甲", "Q1", "sp2"), ("甲", "Q2", None),
        ("乙", "Q1", "sp3"), ("乙", "Q2", "sp3"),
    ])
    candidates = make_candidates({
        "sp1": ["共有种"], "sp2": ["共有种"], "sp3": ["另一种"],
    })
    result = run_analysis(records, candidates)
    assert result["errors"] == []
    # 甲:1 个物种占 1/2 样方,E(1)=0.5;乙:1 个物种占 2/2 样方,E(1)=1
    assert result["rows"][0]["min_a"] == pytest.approx(0.5)
    assert result["rows"][0]["min_b"] == pytest.approx(1.0)
    # k=2 时两地都全抽,各检出 1 种,持平
    assert verdicts(result) == ["b_richer", "tie"]


def test_varies_and_examples_flip_order():
    # 甲的期望随鉴定严格跨越乙的固定期望:sp1→d1 时甲={d1:3, d2:1},
    # sp1→new 时甲={new:2, d1:1, d2:1};乙固定为 {x:2, y:2}
    records = make_records([
        ("甲", "Q1", "sp1"), ("甲", "Q2", "sp1"), ("甲", "Q3", "d1"), ("甲", "Q4", "d2"),
        ("乙", "Q1", "x"), ("乙", "Q2", "x"), ("乙", "Q3", "y"), ("乙", "Q4", "y"),
    ])
    candidates = make_candidates({
        "sp1": ["d1", "new"], "d1": ["d1"], "d2": ["d2"], "x": ["x"], "y": ["y"],
    })
    result = run_analysis(records, candidates)
    assert result["errors"] == []
    # k=1:两地 E 恒为 1 → 持平;k=2..4:甲 ∈ {1.5, 11/6} 跨越乙的 5/3 → 随鉴定而变
    assert verdicts(result) == ["tie", "varies", "varies", "varies"]
    row2 = result["rows"][1]
    ex = {e["sign"]: e for e in row2["examples"]}
    assert set(ex) == {1, -1}
    assert ex[-1]["e_a"] == pytest.approx(1.5)                 # sp1→d1
    assert ex[-1]["e_b"] == pytest.approx(5 / 3)
    assert ex[1]["e_a"] == pytest.approx(11 / 6)               # sp1→new
    assert ex[1]["e_b"] == pytest.approx(5 / 3)


def test_uniform_resolution_across_plots():
    # 同一暂定种出现在两片样地,鉴定必须统一:sp1→x 会让两片同时变化
    records = make_records([
        ("甲", "Q1", "sp1"), ("甲", "Q2", None),
        ("乙", "Q1", "sp1"), ("乙", "Q2", "det"),
    ])
    candidates = make_candidates({"sp1": ["u", "v"], "det": ["u"]})
    result = run_analysis(records, candidates)
    assert result["errors"] == []
    # k=1:sp1→u 时甲 {u:1}、乙 {u:2}(sp1 与 det 合并);sp1→v 时甲 {v:1}、乙 {v:1, u:1}
    #   → E甲(1)=0.5 < E乙(1)=1,两种鉴定下一致,恒乙丰富
    # k=2(全抽):甲恒检出 1 种;sp1→u 时乙也 1 种(持平),sp1→v 时乙 2 种(乙丰富)
    #   → 结论随鉴定而变,两套示例的排序为「持平」与「乙更丰富」
    assert verdicts(result) == ["b_richer", "varies"]
    signs = {ex["sign"] for ex in result["rows"][1]["examples"]}
    assert signs == {0, -1}


# ---------------------------------------------------------------------------
# 数据校验:有误即不给结论
# ---------------------------------------------------------------------------

def test_error_on_three_plots():
    records = make_records([
        ("甲", "Q1", "sp1"), ("乙", "Q1", "sp1"), ("丙", "Q1", "sp1"),
    ])
    candidates = make_candidates({"sp1": ["x"]})
    result = run_analysis(records, candidates)
    assert any("两片样地" in e for e in result["errors"])
    assert "rows" not in result


def test_error_on_too_many_quadrats():
    records = make_records(
        [("甲", f"Q{i}", "sp1") for i in range(1, 22)] + [("乙", "Q1", "sp1")]
    )
    candidates = make_candidates({"sp1": ["x"]})
    result = run_analysis(records, candidates)
    assert any("超过上限 20" in e for e in result["errors"])


def test_error_on_missing_candidate():
    records = make_records([("甲", "Q1", "sp1"), ("乙", "Q1", "sp2")])
    candidates = make_candidates({"sp1": ["x"]})
    result = run_analysis(records, candidates)
    assert any("sp2" in e and "候选" in e for e in result["errors"])


def test_error_on_too_many_candidates():
    records = make_records([("甲", "Q1", "sp1"), ("乙", "Q1", "sp1")])
    candidates = make_candidates({"sp1": ["a", "b", "c", "d"]})
    result = run_analysis(records, candidates)
    assert any("超过上限 3" in e for e in result["errors"])


def test_error_on_too_many_ambiguous_species():
    records = make_records(
        [("甲", "Q1", f"sp{i}") for i in range(1, 10)] + [("乙", "Q1", "det")]
    )
    candidates = make_candidates(
        {**{f"sp{i}": [f"a{i}", f"b{i}"] for i in range(1, 10)}, "det": ["det"]}
    )
    result = run_analysis(records, candidates)
    assert any("超过上限 8" in e for e in result["errors"])


def test_error_on_missing_column():
    records = "样地,样方号\n甲,Q1\n乙,Q1\n"
    candidates = make_candidates({"sp1": ["x"]})
    result = run_analysis(records, candidates)
    assert any("缺少所需列" in e for e in result["errors"])


def test_error_on_empty_quadrat_label():
    records = "plot,quadrat,species\n甲,,sp1\n乙,Q1,sp1\n"
    candidates = make_candidates({"sp1": ["x"]})
    result = run_analysis(records, candidates)
    assert any("样方号为空" in e for e in result["errors"])


def test_warning_on_unused_candidate_species():
    records = make_records([("甲", "Q1", "sp1"), ("乙", "Q1", "sp1")])
    candidates = make_candidates({"sp1": ["x"], "sp9": ["y"]})
    result = run_analysis(records, candidates)
    assert result["errors"] == []
    assert any("sp9" in w for w in result["warnings"])


def test_maximum_scale_runs():
    # 上限规模:每地 20 样方、8 个多候选暂定种、每种 3 候选(6561 套鉴定)
    rows, cand = [], {}
    for i in range(1, 9):
        cand[f"sp{i}"] = [f"a{i}", f"b{i}", f"c{i}"]
    cand["det"] = ["det"]
    for plot in ("甲", "乙"):
        for q in range(1, 21):
            rows.append((plot, f"Q{q}", "det"))
            for i in range(1, 9):
                if (q + i) % 3 == 0:
                    rows.append((plot, f"Q{q}", f"sp{i}"))
    result = run_analysis(make_records(rows), make_candidates(cand))
    assert result["errors"] == []
    assert result["summary"]["n_combos"] == 3 ** 8
    assert len(result["rows"]) == 20
