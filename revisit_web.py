"""复访页 Web 层:选目标种、按队/复访次上传格级 CSV、查看批次状态、下载判定 CSV。"""

import io
import os

from flask import (
    Blueprint, Response, abort, render_template, request, send_from_directory,
)

from revisit import (
    CANDIDATE_MAP, CELLS_PER_QUADRAT, ROSTER, TARGETS, RevisitStore,
    parse_submission,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SAMPLE_DIR = os.path.join(BASE_DIR, "sample_data")
SAMPLE_FILES = {
    "revisit_a_v1.csv", "revisit_a_v1_replace.csv",
    "revisit_a_v2.csv", "revisit_b_v1.csv",
}

bp = Blueprint("revisit", __name__, url_prefix="/revisit")

_stores = {}


def get_store():
    """按 DB 路径复用存储实例;测试可通过 REVISIT_DB 指向临时数据库。"""
    path = os.environ.get(
        "REVISIT_DB", os.path.join(BASE_DIR, "instance", "revisit.db")
    )
    if path not in _stores:
        _stores[path] = RevisitStore(path)
    return _stores[path]


def _decode(raw):
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _render(error=None, notice=None):
    store = get_store()
    return render_template(
        "revisit.html",
        targets=TARGETS,
        target=store.get_target(),
        status=store.status(),
        roster=ROSTER,
        cells=CELLS_PER_QUADRAT,
        n_species=len(CANDIDATE_MAP),
        error=error,
        notice=notice,
    )


@bp.route("/")
def page():
    return _render()


@bp.route("/submit", methods=["POST"])
def submit():
    team = request.form.get("team", "").strip()
    visit_raw = request.form.get("visit", "").strip()
    f = request.files.get("submission_file")

    if not team:
        return _render(error="请填写调查队队名。")
    if visit_raw not in {"1", "2"}:
        return _render(error="请选择第 1 或第 2 次复访。")
    visit = int(visit_raw)
    if f is None or not f.filename:
        return _render(error="请上传格级记录 CSV。")

    text = _decode(f.read())
    if text is None:
        return _render(error="文件编码无法识别(请使用 UTF-8 或 GB18030 编码的 CSV)。")
    try:
        rows = parse_submission(text)
        result = get_store().submit_batch(team, visit, rows)
    except ValueError as exc:
        # 解析或事务失败:原批次与原判定保持不变
        return _render(error=str(exc))

    action = "重报替换" if result["action"] == "replace" else "首次提交"
    notice = (
        f"{action}成功:队「{team}」第 {visit} 次复访,写入 {result['n_rows']} 条格记录;"
        f"按规则仅重判新旧表涉及的 {result['n_rejudged']} 个样方"
        f"(其余样方判定保持不变),批次与判定已一起生效。"
    )
    return _render(notice=notice)


@bp.route("/target", methods=["POST"])
def update_target():
    target = request.form.get("target", "").strip()
    if target not in TARGETS:
        return _render(error=f"目标种「{target}」不在候选字典中。")
    store = get_store()
    if target == store.get_target():
        return _render(notice=f"目标种本来就是「{target}」,无需重判。")
    n = store.set_target(target)
    return _render(
        notice=f"目标种已切换为「{target}」,配置与全部 {n} 个样方、两次复访的判定"
               f"在同一事务内重判并生效。"
    )


@bp.route("/download")
def download():
    # 单条只读查询的一致快照:换报事务进行中也可下载,且整份文件只读同一已提交状态
    content = get_store().build_download_csv()
    return Response(
        "\ufeff" + content,  # UTF-8 BOM,便于 Excel 直接打开中文
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": "attachment; filename=revisit_verdicts.csv"
        },
    )


@bp.route("/sample/<path:filename>")
def sample_file(filename):
    if filename not in SAMPLE_FILES:
        abort(404)
    return send_from_directory(SAMPLE_DIR, filename, as_attachment=True)
