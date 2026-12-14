# syntax=docker/dockerfile:1.7
FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-trixie AS python-base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=6 \
    HOME=/home/librarian TOKENIZERS_PARALLELISM=false HF_HUB_DISABLE_TELEMETRY=1
RUN groupadd --gid 10001 librarian && useradd --create-home --uid 10001 --gid 10001 librarian \
    && mkdir -p /opt/librarian /results /entry \
    && chown 10001:10001 /results
WORKDIR /opt/librarian

FROM python-base AS search-libs
ARG SEARCH_LOCK=models.txt
COPY requirements/${SEARCH_LOCK} /tmp/requirements.txt
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TRUSTED_HOST
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --only-binary=:all: --cache-dir /root/.cache/pip -r /tmp/requirements.txt \
    && python -m pip check

# Weight layers are independent of each other and of the CPU/CUDA runtime.
FROM python-base AS model-fetcher
COPY requirements/models.txt /tmp/model-constraints.txt
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TRUSTED_HOST
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --only-binary=:all: --cache-dir /root/.cache/pip -c /tmp/model-constraints.txt huggingface-hub
COPY deploy/fetch_models.py /tmp/fetch_models.py
ARG BUNDLE_SEARCH_MODELS=1
ARG HF_SEARCH_ENDPOINT=https://huggingface.co

FROM model-fetcher AS embedding-weights
ARG BUNDLE_EMBEDDING
RUN --mount=type=cache,target=/root/.cache/huggingface \
    HF_ENDPOINT="$HF_SEARCH_ENDPOINT" HF_HOME=/root/.cache/huggingface python /tmp/fetch_models.py embedding

FROM model-fetcher AS llm-weights
ARG BUNDLE_LLM
RUN --mount=type=cache,target=/root/.cache/huggingface \
    HF_ENDPOINT="$HF_SEARCH_ENDPOINT" HF_HOME=/root/.cache/huggingface python /tmp/fetch_models.py llm

FROM search-libs AS index
RUN install -d -m 0750 -o 10001 -g 10001 /var/lib/librarian/models
COPY --link --from=embedding-weights /opt/models/embedding/ /opt/models/embedding/
COPY --link --from=llm-weights /opt/models/llm/ /opt/models/llm/
COPY app/ app/
COPY migrations/ migrations/
COPY worker_index/ worker_index/
USER 10001:10001
CMD ["python", "-m", "worker_index"]

FROM python-base AS convert
RUN apt-get update && apt-get install -y --no-install-recommends \
      djvulibre-bin fonts-dejavu-core ghostscript libgl1 libglib2.0-0t64 libgomp1 \
      pandoc poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus unpaper \
    && rm -rf /var/lib/apt/lists/*
ARG DOCLING_LOCK=docling.txt
COPY requirements/core.txt requirements/ocr.txt /tmp/locks/
COPY requirements/${DOCLING_LOCK} /tmp/locks/docling.txt
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TRUSTED_HOST
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --only-binary=:all: --cache-dir /root/.cache/pip -r /tmp/locks/core.txt \
    && python -m venv /opt/ocr \
    && /opt/ocr/bin/python -m pip install --only-binary=:all: --cache-dir /root/.cache/pip -r /tmp/locks/ocr.txt \
    && python -m venv /opt/docling \
    && /opt/docling/bin/python -m pip install --only-binary=:all: --cache-dir /root/.cache/pip -r /tmp/locks/docling.txt \
    && python -m pip check && /opt/ocr/bin/python -m pip check && /opt/docling/bin/python -m pip check \
    && /opt/ocr/bin/ocrmypdf --version && /opt/docling/bin/python -c "from docling.document_converter import DocumentConverter"
COPY deploy/fetch_models.py /tmp/fetch_models.py
ARG HF_CONVERSION_ENDPOINT=https://huggingface.co
RUN --mount=type=cache,target=/root/.cache/huggingface \
    HF_ENDPOINT="$HF_CONVERSION_ENDPOINT" HF_HOME=/root/.cache/huggingface /opt/docling/bin/python /tmp/fetch_models.py convert
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
COPY app/ app/
COPY worker_convert/ worker_convert/
USER 10001:10001
CMD ["python", "-m", "worker_convert"]

FROM index AS app
COPY --from=web /web/dist/ static/
EXPOSE 8000 8001
CMD ["python", "-m", "app.serve"]
