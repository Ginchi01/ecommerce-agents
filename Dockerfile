# 电商三 Agent 工作台 —— 生产镜像示例
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY backend ./backend
COPY frontend ./frontend

WORKDIR /app/backend
EXPOSE 8002

# 生产建议加 --workers 2；原型单机演示用单进程即可
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8002"]
