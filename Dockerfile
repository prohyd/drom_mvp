FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SELLERCHECK_FEEDBACK_DB_PATH=/data/feedback.sqlite3

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

COPY app ./app
RUN groupadd --gid 10001 sellercheck \
    && useradd --uid 10001 --gid sellercheck --no-create-home --shell /usr/sbin/nologin sellercheck \
    && install -d -m 700 -o sellercheck -g sellercheck /data
USER sellercheck

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2)" || exit 1

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
