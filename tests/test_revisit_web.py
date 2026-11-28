"""复访页 Web 层测试:页面、提交/换报、下载、目标种切换、失败保留、隔离的临时数据库。"""

import io
import os

import pytest

from app import app
import revisit_web
from revisit import DEFAULT_TARGET, ROSTER, TARGETS

HEADER = "样地,样方号,格号,暂定种号,是否查完该格\n"
PLOT_A, PLOT_B = "恢复区甲", "恢复区乙"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = str(tmp_path / "web_revisit.db")
    monkeypatch.setenv("REVISIT_DB", db_path)
    revisit_web._stores.clear()  # 确保每个测试用全新的临时库
    app.config["TESTING"] = True
    return app.test_client()


def upload(client, team, visit, lines, filename="sub.csv"):
    text = HEADER + "\n".join(lines) + "\n"
    return client.post(
        "/revisit/submit",
        data={
            "team": team, "visit": str(visit),
            "submission_file": (io.BytesIO(text.encode("utf-8")), filename),
        },
        content_type="multipart/form-data",
    )


def full_four(plot, quadrat, species_by_cell):
    return [f"{plot},{quadrat},{c},{sp},是" for c, sp in species_by_cell.items()]


def test_page_renders(client):
    resp = client.get("/revisit/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "复访占域分析" in html
    assert DEFAULT_TARGET in html
    for t in TARGETS[:3]:
        assert t in html


def test_full_flow_submit_replace_and_download(client):
    # 甲队第 1 次:Q1 含「栓皮栎」(单候选=目标种)→ 1;Q3 未查全 → 留空
    resp = upload(client, "甲队", 1, [
        *full_four(PLOT_A, "Q1", {1: "油松", 2: "栓皮栎", 3: "", 4: "侧柏"}),
        f"{PLOT_A},Q3,1,胡枝子,是",
        f"{PLOT_A},Q3,2,侧柏,是",
        f"{PLOT_A},Q3,3,,否",
    ])
    assert resp.status_code == 200
    assert "首次提交成功" in resp.get_data(as_text=True)

    # 乙队第 1 次:Q5 四格查全且全部排除 → 0
    resp = upload(client, "乙队", 1, full_four(
        PLOT_A, "Q5", {1: "侧柏", 2: "", 3: "胡枝子", 4: "铁杆蒿"}
    ))
    assert "首次提交成功" in resp.get_data(as_text=True)

    # 甲队换报:Q1 改为排除目标种且四格查全 → 0;Q3 补全 → 0;新增 Q4 → 0
    resp = upload(client, "甲队", 1, [
        *full_four(PLOT_A, "Q1", {1: "油松", 2: "", 3: "侧柏", 4: "胡枝子"}),
        *full_four(PLOT_A, "Q3", {1: "胡枝子", 2: "侧柏", 3: "", 4: "侧柏"}),
        *full_four(PLOT_A, "Q4", {1: "侧柏", 2: "", 3: "胡枝子", 4: ""}),
    ])
    html = resp.get_data(as_text=True)
    assert "重报替换成功" in html
    assert "重判新旧表涉及的 3 个样方" in html  # 仅 Q1/Q3/Q4,乙队 Q5 不受影响

    # 甲队第 2 次:Q1 四格查全、排除 → 0;Q2 仅 3 格查完 → 留空
    resp = upload(client, "甲队", 2, [
        *full_four(PLOT_A, "Q1", {1: "油松", 2: "侧柏", 3: "", 4: "胡枝子"}),
        f"{PLOT_A},Q2,1,油松,是",
        f"{PLOT_A},Q2,2,MS-01,是",
        f"{PLOT_A},Q2,3,羊胡子草,否",
    ])
    assert "首次提交成功" in resp.get_data(as_text=True)

    resp = client.get("/revisit/download")
    assert resp.status_code == 200
    assert resp.headers["Content-Disposition"].startswith("attachment;")
    text = resp.data.decode("utf-8-sig")
    lines = text.strip().splitlines()
    assert lines[0] == "样地,样方号,第1次复访,第2次复访"
    assert len(lines) == 1 + len(ROSTER)
    by_quad = {}
    for ln in lines[1:]:
        plot, quad, _v1, _v2 = ln.split(",")
        by_quad[(plot, quad)] = ln
    assert by_quad[(PLOT_A, "Q1")] == f"{PLOT_A},Q1,0,0"
    assert by_quad[(PLOT_A, "Q3")] == f"{PLOT_A},Q3,0,"
    assert by_quad[(PLOT_A, "Q4")] == f"{PLOT_A},Q4,0,"
    assert by_quad[(PLOT_A, "Q5")] == f"{PLOT_A},Q5,0,"     # 乙队成果保留
    assert by_quad[(PLOT_A, "Q2")].endswith(",")             # 第1次无数据、第2次留空
    assert by_quad[(PLOT_A, "Q6")] == f"{PLOT_A},Q6,,"       # 完全无数据 → 两列皆空


def test_submission_error_keeps_previous_results(client):
    upload(client, "甲队", 1, full_four(
        PLOT_A, "Q1", {1: "栓皮栎", 2: "", 3: "油松", 4: "侧柏"}
    ))
    before = client.get("/revisit/download").data

    # 坏数据:名册外样方 → 整批拒绝,旧结果保留
    resp = upload(client, "甲队", 1, [f"{PLOT_A},Q99,1,油松,是"])
    html = resp.get_data(as_text=True)
    assert "提交失败,原结果保留" in html
    assert "固定样方名册" in html
    assert client.get("/revisit/download").data == before


def test_form_validation_errors(client):
    # 缺队名
    resp = client.post("/revisit/submit", data={"visit": "1"},
                       content_type="multipart/form-data")
    assert "请填写调查队队名" in resp.get_data(as_text=True)
    # 坏复访次
    resp = client.post("/revisit/submit", data={"team": "甲队", "visit": "3"},
                       content_type="multipart/form-data")
    assert "第 1 或第 2 次复访" in resp.get_data(as_text=True)
    # 缺文件
    resp = client.post("/revisit/submit", data={"team": "甲队", "visit": "1"},
                       content_type="multipart/form-data")
    assert "请上传" in resp.get_data(as_text=True)


def test_gb18030_encoding_accepted(client):
    text = HEADER + f"{PLOT_A},Q1,1,栓皮栎,是\n"
    resp = client.post(
        "/revisit/submit",
        data={
            "team": "甲队", "visit": "1",
            "submission_file": (io.BytesIO(text.encode("gb18030")), "s.csv"),
        },
        content_type="multipart/form-data",
    )
    assert "首次提交成功" in resp.get_data(as_text=True)
    out = client.get("/revisit/download").data.decode("utf-8-sig")
    assert f"{PLOT_A},Q1,1," in out


def test_switch_target_rejudges_all(client):
    upload(client, "甲队", 1, full_four(
        PLOT_A, "Q1", {1: "栓皮栎", 2: "", 3: "油松", 4: "侧柏"}
    ))
    assert "栓皮栎" in client.get("/revisit/").get_data(as_text=True)

    resp = client.post("/revisit/target", data={"target": "油松"})
    assert "切换为「油松」" in resp.get_data(as_text=True)
    out = client.get("/revisit/download").data.decode("utf-8-sig")
    assert f"{PLOT_A},Q1,1," in out  # 油松也是单候选记录 → 仍判 1

    resp = client.post("/revisit/target", data={"target": "狗牙根"})
    out = client.get("/revisit/download").data.decode("utf-8-sig")
    assert f"{PLOT_A},Q1,0," in out  # 四格查全且记录不含狗牙根 → 0

    resp = client.post("/revisit/target", data={"target": "字典外物种"})
    assert resp.status_code == 200
    assert "不在候选字典中" in resp.get_data(as_text=True)


def test_sample_downloads(client):
    for name in ("revisit_a_v1.csv", "revisit_a_v1_replace.csv",
                 "revisit_a_v2.csv", "revisit_b_v1.csv"):
        resp = client.get(f"/revisit/sample/{name}")
        assert resp.status_code == 200
        assert "样地" in resp.data.decode("utf-8-sig")
    assert client.get("/revisit/sample/secret.txt").status_code == 404


def test_sample_scenario_end_to_end(client):
    """按 README 演示顺序走一遍内置四份样例,核对最终下载表。"""
    base = os.path.join(os.path.dirname(os.path.dirname(__file__)), "sample_data")

    def post_file(team, visit, filename):
        with open(os.path.join(base, filename), "rb") as fh:
            return client.post(
                "/revisit/submit",
                data={"team": team, "visit": str(visit),
                      "submission_file": (fh, filename)},
                content_type="multipart/form-data",
            )

    assert "首次提交成功" in post_file("甲队", 1, "revisit_a_v1.csv").get_data(as_text=True)
    assert "首次提交成功" in post_file("乙队", 1, "revisit_b_v1.csv").get_data(as_text=True)
    html = post_file("甲队", 1, "revisit_a_v1_replace.csv").get_data(as_text=True)
    assert "重报替换成功" in html
    assert "首次提交成功" in post_file("甲队", 2, "revisit_a_v2.csv").get_data(as_text=True)

    text = client.get("/revisit/download").data.decode("utf-8-sig")
    by_quad = {}
    for ln in text.strip().splitlines()[1:]:
        plot, quad, v1, v2 = ln.split(",")
        by_quad[(plot, quad)] = (v1, v2)

    # 第 1 次复访(第 2 次复访的断言见下方)
    assert by_quad[(PLOT_A, "Q1")][0] == "1"        # 栓皮栎单候选 → 1
    assert by_quad[(PLOT_A, "Q2")][0] == ""         # MS-01 无法排除目标种 → 留空
    assert by_quad[(PLOT_A, "Q3")][0] == "0"        # 换报补全四格且全部排除 → 0
    assert by_quad[(PLOT_A, "Q4")][0] == ""         # 含 MS-01,无法排除 → 留空(原为 1)
    assert by_quad[(PLOT_A, "Q5")][0] == "0"        # 乙队四格查全
    assert by_quad[(PLOT_B, "Q1")][0] == "0"        # 乙队四格查全(MS-03 不含栓皮栎)
    # 第 2 次复访
    assert by_quad[(PLOT_A, "Q1")][1] == "0"          # 四格查全且记录排除栓皮栎
    assert by_quad[(PLOT_A, "Q2")][1] == ""           # 四格查全但含 MS-01,无法排除
    assert by_quad[(PLOT_A, "Q3")][1] == ""           # done=否,仅两格查完
