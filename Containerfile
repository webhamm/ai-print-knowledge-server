# One image for the worker, the API, and the test suite.
FROM docker.io/library/python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    HF_HOME=/models/hf \
    APKS_DATA=/data \
    APKS_DB=/var/lib/ai-print-knowledge-server/index.sqlite

# pandoc: exports. tesseract: OCR. pango/harfbuzz: WeasyPrint (PDF export).
# libgl1/libglib2.0-0: OpenCV, pulled in by Docling. Fonts: PDF export and OCR tests.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      pandoc tesseract-ocr tesseract-ocr-eng \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 \
      libgl1 libglib2.0-0 \
      fonts-dejavu-core fonts-liberation \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

COPY src ./src
RUN uv sync --frozen

RUN mkdir -p /data /var/lib/ai-print-knowledge-server /models
CMD ["ai-print-knowledge-server", "--help"]
