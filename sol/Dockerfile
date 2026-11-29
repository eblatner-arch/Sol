# Stage 1: Build React + Vite PWA Frontend
FROM node:22-bookworm-slim AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Lean Python 3.12 Runtime (FastAPI + SQLite WAL + Nightly Scheduler)
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    DATABASE_PATH=/data/budget.db

WORKDIR /app

COPY backend/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm -f /tmp/requirements.txt

COPY __init__.py /app/sol/__init__.py
COPY backend/ /app/sol/backend/
COPY --from=frontend-builder /build/frontend/dist /app/sol/frontend/dist
COPY run.sh /run.sh
RUN chmod +x /run.sh && mkdir -p /data

EXPOSE 8000
CMD ["/run.sh"]
