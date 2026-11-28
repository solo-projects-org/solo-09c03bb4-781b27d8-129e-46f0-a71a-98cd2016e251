"""Flask 应用工厂。"""

from __future__ import annotations

from flask import Flask

from .db import init_db, resolve_db_path


def create_app(db_path: str | None = None) -> Flask:
    app = Flask(__name__)
    path = resolve_db_path(db_path)
    app.config["DB_PATH"] = path
    # 本地工具型应用，放宽上传体积限制（大样本导入）。
    app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024
    init_db(path)

    # 兼容“已有底表、无需重导”的旧库：启动时一次性补建估补依据快照。
    # 这是一次迁移，不发生在下载请求里；此后依据只由导入/勘误在提交事务内更新。
    from .services import ensure_imputation_ready

    ensure_imputation_ready(path)

    from .routes import bp

    app.register_blueprint(bp)

    @app.template_filter("fixed6")
    def fixed6(value):
        if value is None:
            return "无数据"
        return f"{value:.6f}"

    @app.template_filter("pct2")
    def pct2(value):
        if value is None:
            return "—"
        return f"{value * 100:.2f}%"

    @app.template_filter("intcomma")
    def intcomma(value):
        try:
            return f"{int(value):,}"
        except (TypeError, ValueError):
            return str(value)

    @app.template_filter("status_key")
    def status_key(value):
        return {"实报": "actual", "估补": "imputed", "待补采": "pending"}.get(
            value, "unknown"
        )

    return app


# 便于 `flask --app app run` 与 gunicorn `app:app` 直接发现应用对象。
app = create_app()
