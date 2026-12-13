FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/src PATH=/app/.venv/bin:$PATH
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.8
ARG DEBIAN_MIRROR=https://deb.debian.org
RUN sed -i "s|http://deb.debian.org|$DEBIAN_MIRROR|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends libreoffice-writer fonts-noto-cjk poppler-utils tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock ./
RUN UV_CONCURRENT_DOWNLOADS=2 UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=5 uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY alembic.ini ./
RUN useradd --create-home --uid 10001 app && mkdir -p /workspaces /var/log/research && chown app:app /workspaces /var/log/research
USER 10001:10001
