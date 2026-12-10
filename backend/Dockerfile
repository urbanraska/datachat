# DataChat backend (FastAPI) for Google Cloud Run
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    DATACHAT_DATA_DIR=/tmp/datachat

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# only the application code goes into the image (see .dockerignore)
COPY app ./app

# Cloud Run sets $PORT (8080). The demo database is built on first start.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
