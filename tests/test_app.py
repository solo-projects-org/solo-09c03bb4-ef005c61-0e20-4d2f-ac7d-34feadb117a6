"""Web 层测试:页面、样例分析、上传与报错路径。"""

import io

import pytest

from app import app


@pytest.fixture()
def client():
    app.config["TESTING"] = True
    return app.test_client()


def test_index_page(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "记录表" in html and "候选表" in html
    assert "使用内置样例分析" in html


def test_sample_analysis(client):
    resp = client.post("/analyze", data={"use_sample": "1"})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "恢复区甲" in html and "恢复区乙" in html
    assert "始终更丰富" in html
    assert "结论随鉴定而变" in html
    assert "导致不同排序的两套鉴定" in html
    assert "合法鉴定共 12 套" in html


def test_upload_valid_files(client):
    records = "plot,quadrat,species\n甲,Q1,sp1\n乙,Q1,sp1\n"
    candidates = "species,candidate\nsp1,x\n"
    resp = client.post("/analyze", data={
        "records_file": (io.BytesIO(records.encode("utf-8")), "r.csv"),
        "candidates_file": (io.BytesIO(candidates.encode("utf-8")), "c.csv"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "两地始终持平" in html


def test_upload_invalid_data_shows_errors_without_verdict(client):
    records = "plot,quadrat,species\n甲,Q1,sp1\n乙,Q1,sp1\n丙,Q1,sp1\n"
    candidates = "species,candidate\nsp1,x\n"
    resp = client.post("/analyze", data={
        "records_file": (io.BytesIO(records.encode("utf-8")), "r.csv"),
        "candidates_file": (io.BytesIO(candidates.encode("utf-8")), "c.csv"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "资料有误,当次不给结论" in html
    assert "两片样地" in html
    assert "逐抽样量比较" not in html


def test_missing_files(client):
    resp = client.post("/analyze", data={}, content_type="multipart/form-data")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "请上传" in html


def test_gb18030_encoding_accepted(client):
    records = "样地,样方号,暂定种号\n甲,Q1,sp1\n乙,Q1,sp1\n"
    candidates = "暂定种号,候选物种\nsp1,x\n"
    resp = client.post("/analyze", data={
        "records_file": (io.BytesIO(records.encode("gb18030")), "r.csv"),
        "candidates_file": (io.BytesIO(candidates.encode("gb18030")), "c.csv"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 200
    assert "两地始终持平" in resp.get_data(as_text=True)


def test_sample_download(client):
    resp = client.get("/sample/records.csv")
    assert resp.status_code == 200
    assert "恢复区甲" in resp.get_data(as_text=True)
    assert client.get("/sample/candidates.csv").status_code == 200
    assert client.get("/sample/secret.txt").status_code == 404


def test_health(client):
    assert client.get("/health").status_code == 200
