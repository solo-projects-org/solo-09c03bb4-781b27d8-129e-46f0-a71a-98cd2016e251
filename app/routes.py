"""HTTP 层：网页 + JSON API。

网页路由（表单 POST）：
  GET  /                       结果页
  POST /                       按 form_type 分发（import / errata / example）
  POST /households/import      导入底表（整表原子替换）
  POST /errata/upload          上传勘误（整批原子更新）
  POST /examples/apply         一键应用“改收入 / 换区”样例
  GET  /examples/<kind>.csv    下载与当前底表匹配的样例单行 CSV

JSON API：
  GET  /api/stats              基尼及同区/跨区贡献
  GET  /api/households         底表明细
  POST /api/import             导入（multipart 或原始 CSV body）
  POST /api/errata             勘误
  POST /api/example            {"kind": "income" | "district"}

另附 /import、/errata、/upload 等别名，方便不同调用习惯。
"""

from __future__ import annotations

from typing import Optional, Tuple

from flask import (
    Blueprint,
    current_app,
    jsonify,
    render_template,
    request,
    Response,
)

from . import services
from .parsing import (
    CsvValidationError,
    parse_household_csv,
    records_to_csv,
)
from .services import BatchRejected, WriteFailed

bp = Blueprint("main", __name__)

# 无样本时样例卡片展示的 CSV（与“载入演示底表后一键试用”的结果一致）。
_DEMO_RECORDS = parse_household_csv(services.DEMO_CSV.encode("utf-8"))


def _db() -> str:
    return current_app.config["DB_PATH"]


def _wants_json() -> bool:
    if request.path.startswith("/api/"):
        return True
    if request.values.get("format") == "json":
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept.split(",")[0]


def _read_upload_bytes() -> bytes:
    """从 multipart 任意常见字段名取文件；没有文件时把原始 body 当 CSV。"""
    if request.files:
        for name in ("file", "csv", "upload", "data", "base_file", "errata_file"):
            storage = request.files.get(name)
            if storage is not None and storage.filename:
                return storage.read()
        storage = next(iter(request.files.values()))
        return storage.read()
    return request.get_data() or b""


def _example_previews() -> Tuple[str, str, bool]:
    """返回当前数据下（或演示数据上）的改收入、换区样例 CSV 文本。"""
    income_rec = services.build_income_example(_db())
    district_rec = services.build_district_example(_db())
    if income_rec is not None and district_rec is not None:
        return records_to_csv([income_rec]), records_to_csv([district_rec]), False

    def _rows_from_demo():
        return [
            {"id": r.id, "district": r.district, "income": r.income}
            for r in _DEMO_RECORDS
        ]

    rows = _rows_from_demo()
    income_rec = services.income_example_from_rows(rows)
    district_rec = services.district_example_from_rows(rows)
    return records_to_csv([income_rec]), records_to_csv([district_rec]), True


def _page_context(
    *,
    message: Optional[str] = None,
    error: Optional[str] = None,
    issues: Optional[list] = None,
    applied_csv: Optional[str] = None,
):
    stats_obj = services.stats_from_db(_db())
    stats_dict = stats_obj.to_dict()
    total = stats_obj.count
    households = services.list_households(_db(), limit=500)
    income_example_csv, district_example_csv, demo_preview = _example_previews()
    return {
        "stats": stats_obj,
        "stats_json": stats_dict,
        "message": message,
        "error": error,
        "issues": issues or [],
        "applied_csv": applied_csv,
        "households": households,
        "households_shown": len(households),
        "households_total": total,
        "income_example_csv": income_example_csv,
        "district_example_csv": district_example_csv,
        "demo_preview": demo_preview,
    }


def _finish(
    *,
    message: Optional[str] = None,
    error: Optional[str] = None,
    issues: Optional[list] = None,
    applied_csv: Optional[str] = None,
    json_error_status: int = 422,
):
    ctx = _page_context(
        message=message, error=error, issues=issues, applied_csv=applied_csv
    )
    if _wants_json():
        if error:
            body = {
                "ok": False,
                "error": error,
                "issues": issues or [],
                "stats": ctx["stats_json"],
            }
            return jsonify(body), json_error_status
        body = {
            "ok": True,
            "message": message,
            "stats": ctx["stats_json"],
        }
        if applied_csv is not None:
            body["applied_errata_csv"] = applied_csv
        return jsonify(body), 200
    # 网页表单：校验/写入失败也渲染 200 页面并展示 role=alert，
    # 便于浏览器与常见 HTTP 脚本直接读到“已退回、结果未变”。
    return render_template("index.html", **ctx), 200


# ---------------------------------------------------------------------------
# 页面与健康检查
# ---------------------------------------------------------------------------


@bp.get("/")
def index():
    return _finish()


# 常见结果页路径别名，均渲染同一页面。
@bp.get("/result")
@bp.get("/results")
@bp.get("/gini")
@bp.get("/stats")
def index_alias():
    return _finish()


@bp.get("/health")
def health():
    try:
        with services.db_conn(_db()) as conn:
            conn.execute("SELECT 1").fetchone()
        return jsonify({"status": "ok"})
    except Exception as exc:  # pragma: no cover
        return jsonify({"status": "error", "error": str(exc)}), 500


# ---------------------------------------------------------------------------
# JSON 查询接口
# ---------------------------------------------------------------------------


@bp.get("/api/stats")
def api_stats():
    return jsonify(services.stats_from_db(_db()).to_dict())


@bp.get("/api/households")
def api_households():
    rows = services.list_households(_db())
    return jsonify({"count": len(rows), "households": rows})


# ---------------------------------------------------------------------------
# 导入底表
# ---------------------------------------------------------------------------


def _handle_import():
    raw = _read_upload_bytes()
    try:
        n = services.import_csv_bytes(raw, _db())
    except CsvValidationError as exc:
        return _finish(error=exc.message, issues=exc.issues, json_error_status=400)
    except WriteFailed as exc:
        return _finish(error=str(exc), json_error_status=500)
    return _finish(message=f"底表导入成功：共 {n} 户，已按整批样本出数。")


@bp.post("/households/import")
@bp.post("/import")
@bp.post("/upload/base")
@bp.post("/api/import")
@bp.post("/api/households")
def import_route():
    return _handle_import()


# ---------------------------------------------------------------------------
# 勘误
# ---------------------------------------------------------------------------


def _handle_errata():
    raw = _read_upload_bytes()
    try:
        outcome = services.apply_errata_bytes(raw, _db())
    except CsvValidationError as exc:
        return _finish(error=exc.message, issues=exc.issues, json_error_status=400)
    except BatchRejected as exc:
        return _finish(error=exc.message, issues=exc.issues, json_error_status=422)
    except WriteFailed as exc:
        return _finish(error=str(exc), json_error_status=500)
    return _finish(
        message=f"勘误整批应用成功：更正 {len(outcome.applied)} 户，已按勘误后的完整样本重算。",
        applied_csv=outcome.csv_text,
    )


@bp.post("/errata/upload")
@bp.post("/errata")
@bp.post("/upload/errata")
@bp.post("/api/errata")
@bp.post("/api/errata/upload")
def errata_route():
    return _handle_errata()


# ---------------------------------------------------------------------------
# 样例
# ---------------------------------------------------------------------------


def _handle_example(kind: Optional[str]):
    if not kind:
        body = request.get_json(silent=True) or {}
        kind = body.get("kind") or request.values.get("kind")
    if kind not in ("income", "district"):
        msg = "样例类型无效：kind 必须是 income 或 district"
        if _wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        return _finish(error=msg)

    try:
        seeded = services.ensure_demo_data(_db())
        if kind == "income":
            rec = services.build_income_example(_db())
            label = "改收入"
        else:
            rec = services.build_district_example(_db())
            label = "换区"
        if rec is None:  # pragma: no cover - 刚 ensure_demo_data 后必有数据
            raise BatchRejected("当前没有样本，无法生成样例")
        services.apply_errata_records([rec], _db())
    except (CsvValidationError, BatchRejected) as exc:
        return _finish(error=exc.message, issues=exc.issues, json_error_status=422)
    except WriteFailed as exc:
        return _finish(error=str(exc), json_error_status=500)

    csv_text = records_to_csv([rec])
    prefix = "当前库为空，已先载入 6 户演示底表，" if seeded else ""
    return _finish(
        message=f"{prefix}已应用「{label}」样例：户号 {rec.id}。",
        applied_csv=csv_text,
    )


@bp.post("/examples/apply")
@bp.post("/examples")
@bp.post("/api/example")
def example_route():
    kind = request.values.get("kind")
    return _handle_example(kind)


@bp.get("/examples/<kind>.csv")
def example_download(kind: str):
    if kind not in ("income", "district"):
        return Response("not found", status=404)
    if kind == "income":
        rec = services.build_income_example(_db())
        file_stem = "income-example"
    else:
        rec = services.build_district_example(_db())
        file_stem = "district-example"
    if rec is None:
        rows = [
            {"id": r.id, "district": r.district, "income": r.income}
            for r in _DEMO_RECORDS
        ]
        rec = (
            services.income_example_from_rows(rows)
            if kind == "income"
            else services.district_example_from_rows(rows)
        )
    csv_text = records_to_csv([rec])
    return Response(
        "﻿" + csv_text,  # BOM，Excel 直接打开不乱码
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{file_stem}.csv"'
        },
    )


# ---------------------------------------------------------------------------
# 根路径 POST 分发：允许只有一个入口 / 的脚本按 form_type 提交
# ---------------------------------------------------------------------------


@bp.post("/")
@bp.post("/upload")
def root_dispatch():
    form_type = request.values.get("form_type") or request.values.get("action") or ""
    if not form_type:
        if "errata_file" in request.files:
            form_type = "errata"
        elif "base_file" in request.files:
            form_type = "import"
    if form_type == "errata":
        return _handle_errata()
    if form_type in ("example-income", "income-example"):
        return _handle_example("income")
    if form_type in ("example-district", "district-example"):
        return _handle_example("district")
    if form_type.startswith("example"):
        kind = request.values.get("kind")
        return _handle_example(kind)
    return _handle_import()
