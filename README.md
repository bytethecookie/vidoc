# vidoc

Turn a long video into short, captioned clips, or a screen recording into a written guide.
It runs on your own computer. No graphics card needed.

## Try it

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and open it.
2. Download [docker-compose.yml](https://github.com/bytethecookie/vidoc/releases/latest/download/docker-compose.yml)
   into an empty folder.
3. In a terminal in that folder: `docker compose up -d` (about a 1 GB download).
4. Open <http://localhost:8000> for clips or <http://localhost:8001> for guides, and press
   **Connect an AI** for the best results.

[The friend guide](https://github.com/bytethecookie/vidoc/blob/main/share/README.md) explains how to connect Ollama, LM Studio, or a Claude or Codex
subscription, and how to let your own AI agents use vidoc (MCP). The images are built for Intel/AMD computers; newer Macs have to emulate them,
which is slower and untested. Found a problem?
[Open an issue](https://github.com/bytethecookie/vidoc/issues).

The rest of this page is for people who want to build or change it.

## What is in here

Two products in one repository, sharing one core, and a small MCP server (`agent/`) that lets AI
agents use both:

| | **vidoc** (Clips) | **vidoc-docs** (Documentation) |
|---|---|---|
| input | a long recording: podcast, tutorial, stream, screen capture | the same kind of recording |
| output | MP4 clips (individually or zipped), `.srt` sidecars, burned-in captions, 9:16/1:1/4:5/16:9 reframes | quickstart, tutorial, runbook, reference, FAQ or changelog as Markdown, HTML, PDF, DOCX |
| needs | ffmpeg, faster-whisper, OpenCV (+ vendored YuNet face model) | ffmpeg, faster-whisper, OpenCV, Tesseract, reportlab, python-docx |
| image | `docker build -t vidoc -f clips/Dockerfile .` | `docker build -t vidoc-docs -f docs/Dockerfile .` |
| port | 8000 | 8001 |
| docs | [clips/README.md](clips/README.md) | [docs/README.md](docs/README.md) |

Everything runs locally on your CPU: ffmpeg, faster-whisper, OpenCV and (for the docs
product) Tesseract. No GPU, no account, nothing uploaded to a video service. The only thing
that leaves the machine is what goes to the model you configure: the transcript, plus screenshots
if you turn on vision in vidoc-docs. With the offline
`stub` provider, nothing leaves at all.

## Build it yourself

```bash
# both products
docker compose up -d --build           # clips at http://localhost:8000, docs at http://localhost:8001

# just one of them
docker compose -f clips/docker-compose.yml up -d --build
docker compose -f docs/docker-compose.yml up -d --build
```

Command line:

```bash
python -m vidoc.cli --clips 6 --brief "key advice" input.mp4 -o out-clips       # Clips
python -m vidoc_docs.cli input.mp4 -o out-doc --doc-type runbook                # Documentation
```

or through the images:

```bash
docker run --rm -v ./work:/data vidoc       /data/input.mp4 -o /data/out-clips
docker run --rm -v ./work:/data vidoc-docs  /data/input.mp4 -o /data/out-doc
```

The first run downloads the Whisper weights to the mounted data volume (`HF_HOME` is
`/data/huggingface`); after that everything works offline.

## Shared concepts

- **Providers** (both products, chosen in the Settings drawer): `stub` (offline, no AI),
  `ollama` (local model), `openai` (any OpenAI-compatible endpoint), and
  `claude`/`codex`/`gemini`/`cli` - a subscription CLI running inside the container. Both
  images ship Node 22 so you can install a CLI with the **Install CLI in container** button;
  the CLIs live in a named volume at `/opt/cli` and are never bundled in the image.
- **Settings** are per product: `VIDOC_CONFIG` (`/data/vidoc-settings.json`) for Clips and
  `VIDOC_DOCS_CONFIG` (`/data/vidoc-docs-settings.json`) for Documentation. Environment
  variables are starting values, saved settings win over them, and CLI flags override both.
- **Data** lives under `/data/jobs/<run-id>/` on the volume you mount; each product has its
  own history index (`/data/vidoc-history.json`, `/data/vidoc-docs-history.json`).

## Repository layout

```
core/vidoc_core/        shared library: providers, auth, transcription, keyframes, history,
                        settings_base.py, web.py (the routers both apps share), static/ (page
                        shell, base.css, shared.js)
clips/vidoc/            Clips product: server.py, cli.py, routes.py, clips.py, cut.py,
                        captions.py, caption_edits.py, reframe.py, models/, static/
agent/vidoc_mcp/        the MCP server for AI agents, shipped in the vidoc image: server.py (tools), jobs.py (queue),
                        sources.py (links, paths, uploads). Talks to both apps over HTTP
docs/vidoc_docs/        Documentation product: server.py, cli.py, routes.py, pipeline.py,
                        doc.py, crops.py, regions.py, grid.py, render.py, static/
clips/, docs/           each product's Dockerfile, docker-compose.yml, requirements.txt,
                        README.md and THIRD_PARTY.md
core/tests/, clips/tests/, docs/tests/   tests for that layer
tools/                  run_tests.sh and smoke.sh
samples/demo.mp4        the 19s demo the apps serve at /sample.mp4
LICENSE, THIRD_PARTY.md, docker-compose.yml at the root
```

`core/tests/test_layering.py` enforces the boundary with an AST scan: `vidoc_core` imports
no product package, `vidoc` and `vidoc_docs` import only `vidoc_core` and never each other.

## Tests

```bash
docker run --rm --entrypoint bash vidoc -c 'bash tools/run_tests.sh clips'
docker run --rm --entrypoint bash vidoc-docs -c 'bash tools/run_tests.sh docs'
docker run --rm --entrypoint bash vidoc -c 'bash tools/run_tests.sh agent'
```

Everything the tests need is in the image - ffmpeg, the bundled sample and fake providers for
the model paths. No vendor is contacted, no network calls, no LAN hosts. The Playwright
scripts in `clips/tests/` and `docs/tests/` are browser checks: point them at a running
instance with `VIDOC_URL`.

## Licence

MIT - see [LICENSE](LICENSE). Third-party components: [clips/THIRD_PARTY.md](clips/THIRD_PARTY.md)
and [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md).
