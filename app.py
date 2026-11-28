"""便捷启动入口：`python app.py`（也支持 `python wsgi.py`）。

生产/容器使用 gunicorn（见 Dockerfile）。端口取环境变量 PORT，默认 5000。
"""

import os

from app import create_app

application = create_app()
app = application

if __name__ == "__main__":
    application.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
