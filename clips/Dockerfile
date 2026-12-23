# vidoc - Clips. Build from the repo root:
#   docker build -t vidoc -f clips/Dockerfile .
FROM python:3.12-slim

RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    ffmpeg \
    fonts-dejavu-core \
    ca-certificates \
    curl \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y -qq nodejs \
    && rm -rf /var/lib/apt/lists/*

# Node 22 is required by the Claude CLI. No CLIs are baked into the image:
# they are installed by the user into the /opt/cli volume.
RUN node --version && npm --version && mkdir -p /opt/cli/bin

LABEL org.opencontainers.image.title="vidoc" org.opencontainers.image.licenses="MIT"

WORKDIR /app

COPY core/requirements.txt core/requirements.txt
COPY clips/requirements.txt clips/requirements.txt
COPY agent/requirements.txt agent/requirements.txt
RUN pip install --no-cache-dir -r core/requirements.txt -r clips/requirements.txt -r agent/requirements.txt

COPY core core
COPY clips clips
COPY agent agent
COPY samples samples
COPY tools tools
COPY clips/Dockerfile clips/Dockerfile
COPY docker-compose.yml README.md THIRD_PARTY.md LICENSE ./

ENV PYTHONPATH=/app/core:/app/clips:/app/agent
ENV HF_HOME=/data/huggingface
ENV VIDOC_CONFIG=/data/vidoc-settings.json
ENV VIDOC_CLI_PREFIX=/opt/cli
ENV VIDOC_PORT=8000
ENV PATH=/opt/cli/bin:${PATH}

EXPOSE 8000

# CLI:  docker run -v ./work:/data vidoc /data/input.mp4 -o /data/out
# Web:  docker run -p 8000:8000 -v vidoc-cli:/opt/cli -v vidoc-data:/data vidoc --serve
# MCP:  the same image with --entrypoint python and -m vidoc_mcp (see share/docker-compose.yml)
ENTRYPOINT ["python", "-m", "vidoc.cli"]
