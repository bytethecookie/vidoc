#!/usr/bin/env bash
# End-to-end smoke test: build both images, make a synthetic screen recording, run each
# product offline (stub provider, Whisper disabled), then the docs pipeline with a local
# Ollama model if one is listening.
set -euo pipefail

docker build -t vidoc -f clips/Dockerfile .
docker build -t vidoc-docs -f docs/Dockerfile .

docker run --rm --entrypoint bash -v "$PWD/samples:/data" vidoc -c '
  mkdir -p /data
  python -m vidoc.cli /data/demo.mp4 -o /data/out-clips --clips 3 --clip-min 10 --clip-max 30 --brief "key steps" --whisper none
  ls -l /data/out-clips/clips/thumbs
'

docker run --rm --entrypoint bash -v "$PWD/samples:/data" vidoc-docs -c '
  apt-get update -qq >/dev/null && apt-get install -y -qq espeak-ng >/dev/null
  mkdir -p /data
  python docs/tests/gen_test_video.py /data/demo.mp4
  python -m vidoc_docs.cli /data/demo.mp4 -o /data/out-stub --doc-type quickstart --whisper none
  ls -l /data/out-stub
'

if curl -s -m 5 http://localhost:11434/api/version >/dev/null; then
  docker run --rm --entrypoint bash -v "$PWD/samples:/data" \
    -e VIDOC_PROVIDER=ollama -e VIDOC_MODEL=qwen2.5 vidoc-docs -c \
    'python -m vidoc_docs.cli /data/demo.mp4 -o /data/out-ollama --doc-type runbook'
fi
