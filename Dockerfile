FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    GINI_DB_PATH=/data/survey.db

WORKDIR /app

# 先装依赖，利用构建缓存
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 复制应用代码
COPY app ./app
COPY wsgi.py ./wsgi.py

# SQLite 底表目录（compose 绑定挂载 ./data，便于从宿主机直接核对底表文件）
RUN mkdir -p /data

EXPOSE 5000

# 单 worker + 多线程，避免多进程写 SQLite 的锁竞争；busy_timeout 兜底。
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "8", "--worker-class", "gthread", "--timeout", "120", "wsgi:app"]
