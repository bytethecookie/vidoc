# vidoc-docs - Documentation. Build from the repo root:
#   docker build -t vidoc-docs -f docs/Dockerfile .
FROM python:3.12-slim

RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    ffmpeg \
    tesseract-ocr \
    ca-certificates \
    curl \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y -qq nodejs \
    && rm -rf /var/lib/apt/lists/*

RUN node --version && npm --version && mkdir -p /opt/cli/bin

LABEL org.opencontainers.image.title="vidoc-docs" org.opencontainers.image.licenses="MIT"

WORKDIR /app

COPY core/requirements.txt core/requirements.txt
COPY docs/requirements.txt docs/requirements.txt
RUN pip install --no-cache-dir -r core/requirements.txt -r docs/requirements.txt

COPY core core
COPY docs docs
COPY samples samples
COPY tools tools
COPY docs/Dockerfile docs/Dockerfile
COPY docker-compose.yml README.md THIRD_PARTY.md LICENSE ./

ENV PYTHONPATH=/app/core:/app/docs
ENV HF_HOME=/data/huggingface
ENV VIDOC_DOCS_CONFIG=/data/vidoc-docs-settings.json
ENV VIDOC_CLI_PREFIX=/opt/cli
ENV VIDOC_PORT=8001
ENV PATH=/opt/cli/bin:${PATH}

EXPOSE 8001

# CLI:  docker run -v ./work:/data vidoc-docs /data/input.mp4 -o /data/out --doc-type runbook
# Web:  docker run -p 8001:8001 -v vidoc-docs-cli:/opt/cli -v vidoc-docs-data:/data vidoc-docs --serve
ENTRYPOINT ["python", "-m", "vidoc_docs.cli"]
