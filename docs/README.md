# vidoc-docs - Documentation

Turn a screen recording, a product walkthrough or a lesson into a written document -
quickstart, tutorial, runbook, reference page, FAQ or changelog - as Markdown, HTML, PDF or
DOCX, with the relevant screens cropped out of the video and placed in the document.

Everything runs locally: ffmpeg, faster-whisper, OpenCV and Tesseract on your CPU. No GPU, no
account, nothing uploaded to a video service.

## Quickstart

```bash
docker build -t vidoc-docs -f docs/Dockerfile .
docker run -d --name vidoc-docs -p 8001:8001 --add-host host.docker.internal:host-gateway \
  -v vidoc-docs-data:/data -v vidoc-docs-cli:/opt/cli -v vidoc-docs-logins:/root vidoc-docs --serve  # http://localhost:8001
# or, from the repo root:
docker compose -f docs/docker-compose.yml up -d --build
```

Command line:

```bash
docker run --rm -v ./work:/data vidoc-docs /data/input.mp4 -o /data/out --doc-type runbook
```

The first run downloads the Whisper weights to `/data/huggingface` (`HF_HOME`); after that
everything is offline.

## The UI

Drop a video (mp4, mov, mkv, webm or avi), then:

- **What should it become?** Quickstart, Tutorial, Runbook, Reference, FAQ or Changelog.
- **Title** (the file name is used if it is empty) and a note about the **style** you want.
- **Save as** Markdown, a web page, PDF or Word. This applies to the run you start; the defaults
  are in Settings.
- **Write it up** runs in the background and the page ticks off the steps. You can close it and
  come back to the same address, or open the run later from **Recent**.
- **The result** shows the document with a download button per format and **Copy Markdown**. The
  preview is rendered in a sandboxed iframe and served with a `script-src 'none'` CSP, so markup
  produced by a model cannot execute.

The Settings drawer is shared with the Clips app: which AI to use, its sign-in and the speech
recognition model, plus padding, max frames, crop mode, grid/vision and the default outputs.

## How it works

1. **Keyframes** - ffmpeg samples the video at a fixed fps, OpenCV keeps only frames that
   actually change, and the Whisper transcript groups them into one step per narration span
   (`vidoc_docs/doc.py:group_frames_by_transcript`). Silent frames are merged or dropped.
2. **Transcript** - faster-whisper (`tiny`/`base`, int8, CPU), timestamps per segment.
3. **Regions - no vision model needed.** Each keyframe is OCR'd with Tesseract and differenced
   against the previous frame; the changed area *is* the thing the narrator is talking about.
   Overlapping boxes are merged into candidate regions with ids like `F3R2`.
4. **Writing** - the transcript plus a list of candidate regions (bbox + OCR text) go to the
   model. It emits Markdown with `![caption](crop:F3R2)` tokens. It never has to guess pixels,
   which is where most video-to-document tools break.
5. **Cropping** - tokens are resolved to boxes, padded proportionally (6-12% of the box),
   snapped to the nearest whitespace boundary so nothing is cut mid-word or mid-button, then
   cut. Improbable boxes fall back to the full frame with the area outlined. Crop mode is a
   setting: `tight crop with padding` (default) or `whole frame with the area outlined`. A box
   that is too small is expanded a little rather than returning the whole screen.
6. **Rendering** - Markdown, HTML (images inlined as base64 so the file is self-contained),
   PDF (reportlab) and DOCX (python-docx). No LaTeX, no Pandoc, no GPU.

### Document types

| type | what you get |
|---|---|
| quickstart | prerequisites, numbered steps, one screenshot per step |
| tutorial | a walkthrough following the order shown in the video, with why each step matters |
| runbook | purpose, when to use it, exact steps, verification, rollback notes |
| reference | every screen, control and option that appears in the video |
| faq | question/answer pairs derived from what the video demonstrates |
| changelog | release notes: what changed, as bullets with screenshots |

### Crop modes

| mode | what the figure looks like |
|---|---|
| `crop` (default) | the region is cut out of the frame, expanded by `--padding` (10% of the box by default), saved as its own JPEG |
| `highlight` | the whole frame is kept and the region is outlined with a box - useful when the context around the change matters |

Overlapping boxes on the same frame are merged by IoU (>0.7) so the same panel is not
duplicated five times.

### Vision mode

`--vision` (or the tick in Settings, only enabled for Ollama / OpenAI-compatible providers)
stamps a labelled A-J / 1-10 grid on frames and lets the model answer with cell ranges like
`crop:F3:B2:D5`. Grid cells are far more reliable than pixel coordinates; padding still does
the rest.

### Retry after an expired sign-in

When a CLI provider's session expires, the run fails with `kind: "auth"` and the UI shows a
banner with **Sign in again** and **Try the run again**. A retry re-writes only the document:
the keyframes, transcript and OCR from the failed attempt are reused from
`/data/jobs/<id>/work/stage.json`, so it is quick.

## Flags

```
python -m vidoc_docs.cli [video] -o out
  --serve / --port      run the web UI (default 8001, or VIDOC_PORT)
  --doc-type            quickstart|tutorial|runbook|reference|faq|changelog
  --title / --style     document title and a free-text brief for the model
  --formats             markdown html pdf docx
  --padding             crop padding as a fraction of box size (default 0.10)
  --crop-mode           crop (tight) | highlight (whole frame, region outlined)
  --max-frames          how many keyframes to keep (default 120)
  --fps                 keyframe sampling rate
  --vision              send grid-stamped frames to a vision-capable model
  --provider            stub|ollama|openai|claude|codex|gemini
  --whisper             tiny|base|small|none
```

`POST /convert` starts a run and answers at once with `{job, state, stage, percent}`;
`GET /convert/{job}` returns the stage and, when finished, the same entry the history holds
(steps, crops, outputs, seconds). `sync=1` in the form gives the old one-shot response.
`GET /runs/{job}` is the standalone document page, `/runs/{job}/preview` the sandboxed
preview, `/download/{job}/{format}` the files, `/retry/{job}` the stage-reusing rewrite.

## Settings and environment

Settings live in `VIDOC_DOCS_CONFIG` (default `/data/vidoc-docs-settings.json`), separate from
the Clips app's file. Runs are kept in `/data/jobs/<id>/` with crops under
`/data/jobs/<id>/assets/`, indexed in `/data/vidoc-docs-history.json` (`VIDOC_DOCS_HISTORY`).
Environment variables are starting values: a saved setting wins over them. CLI flags override both.

`VIDOC_PROVIDER`, `VIDOC_MODEL`, `VIDOC_API_KEY`, `VIDOC_BASE_URL`, `VIDOC_OLLAMA_URL`,
`VIDOC_CLI`, `VIDOC_STYLE`, `VIDOC_WHISPER_MODEL`, `VIDOC_WHISPER_DEVICE`,
`VIDOC_WHISPER_COMPUTE`, `VIDOC_NAMES_TERMS`, `VIDOC_JOBS`, `VIDOC_PORT`, `VIDOC_CLI_PREFIX`.

Providers: **stub** (offline, a built-in template turns the transcript and screenshots into a
basic step-by-step draft), **ollama**, **openai** (any OpenAI-compatible endpoint), and
**claude/codex/gemini/cli**, which shell out to a subscription CLI installed into the
`vidoc-docs-cli` volume at `/opt/cli` by the **Install CLI in container** button in the
drawer. Pin a version with `VIDOC_CLI_VERSION_CLAUDE=2.1.318` (or `_CODEX`, `_GEMINI`).
Automating a subscription login this way is ToS grey area - keep it opt-in.

> **Do not bind-mount a host folder into `/opt/cli`.** The container would then write into
> your host's global `node_modules`, and the CLIs would not be isolated from the container's
> Node version. Use the named volume.

## Privacy and resources

Decoding, transcription, OCR and rendering all happen in this container. The only thing that
leaves the machine is the transcript text and region list you send to the model you
configured; with the offline provider nothing leaves at all. Videos, transcripts and crops
live under `/data/jobs/<run-id>/` on the volume you mount, and deleting a run from the UI
removes the folder. No external CDN, no font download, no analytics.

CPU only is the design target: a 10-minute video takes about 2-4 minutes end to end with
`tiny` and 6-10 with `base`; Tesseract is the slowest part. Memory: a few hundred MB for the
Whisper model plus OpenCV headroom.

## Troubleshooting

- **Port 8001 already in use** - change the mapping in `docs/docker-compose.yml`.
- **First run is slow** - it is downloading the Whisper model; use `tiny` on a weak machine.
- **"Your Claude CLI sign-in has expired"** - Settings → Sign in again → Try the run again.
- **No figures in the document** - the video had no legible on-screen text; the pipeline then
  falls back to whole-frame screenshots under "Key screens".
- **PDF or DOCX missing** - those need reportlab / python-docx, which are in this image but
  not in the Clips image. Untick the format in Settings if you do not want them.
- **Convert fails with a provider message** - check the base URL, model name or CLI command in
  Settings; the pre-flight checks are in `core/vidoc_core/providers.py:availability()`.

## Tests

```bash
docker build -t vidoc-docs -f docs/Dockerfile .
docker run --rm --entrypoint bash vidoc-docs -c 'bash tools/run_tests.sh docs'
```

The Playwright check `docs/tests/ui_test.py` exercises the shared drawer and the CLI
lifecycle against mocked endpoints, and `docs/tests/docs_ui_test.py` runs a real conversion
of the bundled `samples/demo.mp4` and checks the cards, stepper, preview, downloads, history
and retry. Point them at an instance with `VIDOC_URL`.

Licence: MIT (see `LICENSE` at the repo root). Third-party components and their licences for
this image: [THIRD_PARTY.md](THIRD_PARTY.md).

The sibling product that cuts short social clips from the same video is
[vidoc (Clips)](../clips/README.md); the shared library is `../core/vidoc_core`.
