# 知线后端镜像：FastAPI + Uvicorn（Python 3.12）
FROM python:3.12-slim

WORKDIR /app

# 先只复制依赖清单，利用层缓存
COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/app backend/app
RUN pip install --no-cache-dir "./backend[dev,agent,retrieval,ingest]"

# 运行所需的项目数据与建库脚本
COPY database database
COPY data data

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

# 密钥只从环境变量注入，不进镜像
CMD ["python", "-m", "uvicorn", "app.web.app:app", "--app-dir", "backend", "--host", "0.0.0.0", "--port", "8000"]
