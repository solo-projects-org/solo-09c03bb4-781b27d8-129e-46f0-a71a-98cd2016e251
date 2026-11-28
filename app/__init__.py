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

    return app


# 便于 `flask --app app run` 与 gunicorn `app:app` 直接发现应用对象。
app = create_app()
