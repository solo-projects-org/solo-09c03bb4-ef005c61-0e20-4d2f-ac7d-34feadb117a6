"""Flask Web 层:上传两份 CSV(或使用内置样例),调用 analysis.run_analysis 并渲染结果。"""

import os

from flask import Flask, abort, render_template, request, send_from_directory

from analysis import run_analysis
from revisit_web import bp as revisit_bp

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SAMPLE_DIR = os.path.join(BASE_DIR, "sample_data")
SAMPLE_RECORDS = "records.csv"
SAMPLE_CANDIDATES = "candidates.csv"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # 2 MB 足够覆盖本问题规模
app.register_blueprint(revisit_bp)


@app.template_filter("fmt")
def _fmt(value, digits=4):
    return f"{value:.{digits}f}"


def _decode(raw):
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _read_upload(field, label, errors):
    f = request.files.get(field)
    if f is None or not f.filename:
        errors.append(f"请上传{label}。")
        return None, ""
    text = _decode(f.read())
    if text is None:
        errors.append(f"{label}的编码无法识别(请使用 UTF-8 或 GB18030 编码的 CSV)。")
    return text, f.filename


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze():
    errors = []
    if request.form.get("use_sample"):
        source = "内置样例"
        records_name, candidates_name = SAMPLE_RECORDS, SAMPLE_CANDIDATES
        with open(os.path.join(SAMPLE_DIR, SAMPLE_RECORDS), encoding="utf-8-sig") as fh:
            records_text = fh.read()
        with open(os.path.join(SAMPLE_DIR, SAMPLE_CANDIDATES), encoding="utf-8-sig") as fh:
            candidates_text = fh.read()
    else:
        source = "上传文件"
        records_text, records_name = _read_upload("records_file", "记录表 CSV", errors)
        candidates_text, candidates_name = _read_upload("candidates_file", "候选表 CSV", errors)

    if errors:
        result = {"errors": errors, "warnings": []}
    else:
        result = run_analysis(records_text, candidates_text)
    return render_template(
        "result.html",
        result=result,
        source=source,
        records_name=records_name,
        candidates_name=candidates_name,
    )


@app.route("/sample/<path:filename>")
def sample_file(filename):
    if filename not in {SAMPLE_RECORDS, SAMPLE_CANDIDATES}:
        abort(404)
    return send_from_directory(SAMPLE_DIR, filename, as_attachment=True)


@app.route("/health")
def health():
    return "ok"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
