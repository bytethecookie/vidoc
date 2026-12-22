# vidoc - Clips

Find the self-contained moments in a long recording, preview and trim them in the browser,
and export them as MP4 (individually or as a zip) with burned-in captions and 9:16 / 1:1 /
4:5 / 16:9 reframing. Everything runs locally: ffmpeg, faster-whisper and OpenCV on your CPU.
No GPU, no account, nothing uploaded to a video service.

## Quickstart

```bash
docker build -t vidoc -f clips/Dockerfile .
docker run -d --name vidoc -p 8000:8000 --add-host host.docker.internal:host-gateway \
  -v vidoc-data:/data -v vidoc-cli:/opt/cli -v vidoc-logins:/root vidoc --serve   # http://localhost:8000
# or, from the repo root:
docker compose -f clips/docker-compose.yml up -d --build
```

Command line:

```bash
docker run --rm -v ./work:/data vidoc /data/input.mp4 -o /data/out-clips \
  --clips 6 --clip-min 20 --clip-max 60 --brief "key advice"
```

The first run downloads the Whisper weights to `/data/huggingface` (`HF_HOME`); after that
everything is offline. `tiny` is ~250 MB and fast, `base` is noticeably better for accented
or fast speech. Set `VIDOC_WHISPER_MODEL=tiny` on a weak machine, or `none` to skip
transcription (clip picking then falls back to scene changes).

## The UI

Drop a video (mp4, mov, mkv, webm or avi), say what you are looking for if you want to, pick how
many clips and how long, and press **Find clips**. The page follows the run; you can close it and
come back to the same address, or open the run later from **Recent**.

The result is a workspace:

- **The clip list.** Each clip has a score, title, hook and length. Click one to work on it: trim
  with the ±0.5 s buttons or by typing `mm:ss`, **Edit the words** of its captions, or read **Why
  this moment**. Untick **Export** on the ones you do not want.
- **The preview.** The still is a real frame made by the same filters as the export, so what you
  see is what you get. Playing it shows the crop and the captions live in the browser; that part
  is an approximation (with **Follow the person** the export moves with the subject, playback
  shows where it starts).
- **Look.** The shape (9:16, 4:5, 1:1, 16:9 or as filmed), what to keep in shot (**Follow the
  person**, **Middle**, **I'll choose**, **Whole picture** with a blurred fill), the caption
  style and position, and an optional `.srt` file.
- **Export** makes every ticked clip; download them one by one or all together.
- **Search again** looks for different moments without transcribing the video a second time.

On a phone the preview sits on top, the look controls open as a sheet, and Export stays at the
bottom of the screen. Light and dark follow the device.

The Settings drawer is shared with vidoc-docs: which AI to use, its sign-in, and the speech
recognition model, plus the Clips-only highlight colour, names and transcript chunk size.

## How the finder works

`vidoc/clips.py` works from the transcript only (no OCR, no keyframe analysis), so it is fast.

- The transcript is cached at `<out>/work/transcript.json`; searching again with different
  parameters does not re-run Whisper.
- For models with a small context the transcript is split into chunks of `clip_chunk_chars`
  characters (default 6000, minimum 1500) with ~15% overlap, and each chunk is asked for
  candidates as strict JSON.
- Small models are handled defensively: fenced or rambling output is salvaged, each chunk is
  retried once with a "return only valid JSON" nudge, and a chunk that still fails is skipped
  with a warning rather than killing the job. Times are clamped to the video, snapped to the
  nearest transcript boundary, forced into the length range, and overlapping picks (more than
  half of the shorter one) are dropped, keeping the higher score.
- With no model connected (provider `stub`) - or when every chunk failed - a heuristic slides
  windows over the sentences and scores them on speech density, clean sentence boundaries,
  internal silence and how closely they match the brief. With no speech at all it falls back to
  scene-change density; if that is empty too you get a clear "no speech found" result instead
  of an exception.
- One JPEG preview per clip (frame at the clip midpoint, 480px wide) is written to
  `<out>/clips/thumbs/`.

## Cutting and exporting

`vidoc/cut.py` re-encodes with ffmpeg (`-ss` before `-i`, libx264 `-crf 20 -preset veryfast`,
AAC 160k, `+faststart`, `yuv420p`), keeps the source resolution and orientation, works on
sources with no audio track, and then measures the result with ffprobe - a cut more than
0.15s off its requested length is reported as a failure rather than shipped.

- `POST /clips/{job}/export` with `{"clips": [{"id": "c1", "start": 12.4, "end": 51.0}]}`
  starts the cut in the background and answers at once (values over 600s or under 1s are
  refused).
- `GET /clips/{job}/export/{export}` gives per-clip progress and the overall percent.
- `GET /clips/{job}/export/{export}/file/{clip_id}` downloads one MP4;
  `GET /clips/{job}/export/{export}/zip` bundles them (`ZIP_STORED`, because MP4 is already
  compressed).
- Files are named `NN-slug-of-title.mp4` under `<job>/exports/<export>/`, and every path is
  checked so nothing can be written or read outside that job directory. Deleting the run
  removes the exports too.

### Burned-in captions

`vidoc/captions.py` writes styled ASS subtitles that libass renders in the *same* encode as
the cut - there is no second pass over the video.

- Word timings come from Whisper (`word_timestamps=True`). A transcript without them - an old
  `transcript.json`, `whisper_model: none`, a model that does not report words - is spread
  over the segment by character count, so nothing crashes.
- `POST /clips/{job}/export` accepts `captions: none|clean|pop|box|minimal` (default `none`)
  and `srt: true`, which writes `NN-slug.srt` next to each MP4 and inside the zip - also when
  `captions: none`, because the sidecar is useful on its own.
  `GET /clips/{job}/export/{export}/srt/{clip_id}` downloads one sidecar.
- Layout is computed from the **output** frame size, not the source: portrait outputs keep
  captions clear of the bottom 22% and the top 10% where the platform UI sits; landscape gets
  an 8% bottom margin.
- `caption_position` (`auto|top|middle|bottom`) and `caption_offset` (-40..40, percent of the
  frame height, positive = up) place the text. A multi-line block always grows away from the
  edge it is anchored to. Only the burned-in text moves - the `.srt` sidecar is identical.
- `pop` lights up the word being spoken in the accent colour. Set the
  colour with `caption_accent` (Settings) or `VIDOC_CAPTION_ACCENT`.

### Editing captions

Whisper (especially `tiny`) mangles proper nouns. Every clip card has a collapsible
**Edit the words** section with the caption lines of that clip: a time chip that seeks the player,
an editable field and a delete/restore button. Typing autosaves (debounced ~600 ms) and the
preview, the export and the `.srt` all show the corrected text. **Fix a word everywhere**
replaces one word across the whole run in a single pass.

- Edits never touch `work/transcript.json`. They live in `work/caption_edits.json` as word
  overrides anchored to **source** time, so they survive a trim, a "Search again", a different
  aspect ratio and a re-export.
- A line with the same number of words keeps the original word timings one for one; a line
  with more or fewer words is spread over the same span in proportion to each word's length,
  with a 0.12s floor per word. Deleting a line hides the caption; the speech is untouched.
- A line is capped at 300 characters, control characters are stripped and whitespace is
  collapsed. Text is escaped for ASS (`\`, `{`, `}` and newlines), so `\{\an8\}` shows up as
  literal text and can never inject an override tag. The browser renders it with
  `textContent`, never `innerHTML`.
- **Undo all edits** clears one card's edits; with no clip it clears the whole run.
- **Names & terms** is passed to Whisper as an `initial_prompt`, which nudges the spelling of
  names - but only when a video is transcribed. A transcript already on disk is reused as it
  is, so fix those with the caption editor.

### Reframing (9:16, 1:1, 4:5, 16:9)

`vidoc/reframe.py` crops or letterboxes a clip to a target aspect from *any* source
orientation. Targets are 1080x1920, 1080x1080, 1080x1350 and 1920x1080, always even so
yuv420p is happy; `original` keeps the source size.

- **smart** follows the subject: it samples the clip at ~3 fps and detects faces with **YuNet**
  (OpenCV Zoo, MIT, a 232 KB ONNX vendored in `vidoc/models/`, hash-checked before use). Faces
  are NMS'd, the biggest is the anchor and a second face is folded in when both still fit. If
  the model is missing or its hash does not match, vidoc logs a warning and falls back to the
  motion centroid, then the last known position, then the frame centre. The window is
  smoothed, has a 30% deadband so it does not twitch, a pan-speed limit, and jumps instantly
  on a hard cut.
- **center** is a fixed crop in the middle; **manual** lets you set the focus point per card;
  **fit** keeps the whole frame over a blurred, zoomed copy of itself (used automatically when
  the target is wider than the source).
- `GET /clips/{job}/preview?clip=c1&aspect=9:16&framing=smart&captions=pop` renders one JPEG
  through the same filter chain the export uses (cached, under 10s).
  `GET /clips/{job}/crop-box` returns the crop window in source pixels, which is what the
  overlay drawn on each card shows.

**Honest limits:** YuNet sees faces roughly 10-300 px tall in the 480 px working frame, so a
small or turned-away person in a wide shot can slip through and smart framing ends up tracking
motion instead. Backlit silhouettes, masks and very busy scenes are the usual misses - if the
window lands on the wrong thing, use `manual` and drag the focus slider, or `center`.

## Flags

```
python -m vidoc.cli [video] -o out
  --serve / --port        run the web UI (default 8000, or VIDOC_PORT)
  --clips N               how many clips to find (1-15)
  --clip-min / --clip-max length range in seconds
  --brief                 what you are looking for, e.g. "key advice"
  --names-terms           Whisper spelling hint for proper nouns
  --chunk-chars           transcript chunk size for small local models
  --accent                caption accent colour
  --provider              stub|ollama|openai|claude|codex|gemini
  --whisper               tiny|base|small|none
  --fps                   scene/keyframe sampling rate
```

## Settings and environment

Settings live in `VIDOC_CONFIG` (default `/data/vidoc-settings.json` on the mounted volume),
so they survive restarts. Environment variables are starting values: once something is saved in
Settings the saved value wins. CLI flags override both. Runs are kept in
`/data/jobs/<id>/` with the history index at `/data/vidoc-history.json`.

`VIDOC_PROVIDER`, `VIDOC_MODEL`, `VIDOC_API_KEY`, `VIDOC_BASE_URL`, `VIDOC_OLLAMA_URL`,
`VIDOC_CLI`, `VIDOC_WHISPER_MODEL`, `VIDOC_WHISPER_DEVICE`, `VIDOC_WHISPER_COMPUTE`,
`VIDOC_CLIP_CHUNK_CHARS`, `VIDOC_CAPTION_ACCENT`, `VIDOC_NAMES_TERMS`, `VIDOC_JOBS`,
`VIDOC_HISTORY`, `VIDOC_PORT`, `VIDOC_CLI_PREFIX` (default `/opt/cli`).

Providers: **stub** (offline, no AI), **ollama** (local model at `VIDOC_OLLAMA_URL`),
**openai** (any OpenAI-compatible endpoint), **claude/codex/gemini/cli** (a subscription CLI
shelled out with `VIDOC_CLI="claude -p"`). The CLI is not baked into the image: install it
with the **Install CLI in container** button in the drawer, which runs
`npm install -g --prefix /opt/cli <pkg>@<version>` as a background job and puts it on the
`vidoc-cli` volume so it survives container recreation. Pin a version with
`VIDOC_CLI_VERSION_CLAUDE=2.1.318` (or `_CODEX`, `_GEMINI`). When a CLI session expires the
run fails with `kind: "auth"` and the UI offers **Sign in again**.

> **Do not bind-mount a host folder into `/opt/cli`.** The container would then write into
> your host's global `node_modules`, and the CLIs would not be isolated from the container's
> Node version. Use the named volume.

## Privacy and resources

Decoding, transcription and cutting all happen in this container; the only thing that leaves
the machine is the transcript text you send to the model you configured. With the offline
provider nothing leaves at all. There is no external CDN, no font download, no analytics.

CPU only is the design target: a 10-minute video takes about 2-4 minutes end to end with
`tiny` and 6-10 with `base`; cutting a clip costs roughly one second per second of output at
`-preset veryfast`. Expect a few hundred MB for the model plus ffmpeg headroom.

## Troubleshooting

- **Port 8000 already in use** - change the mapping in `clips/docker-compose.yml`, or run
  `docker run -p 8010:8000 ... vidoc --serve`.
- **First run is slow** - it is downloading the Whisper model; use `tiny` on a weak machine.
- **"Your Claude CLI sign-in has expired"** - open Settings, Sign in again, then run the
  search again; the transcript of that run is already on disk.
- **No clips found** - lower the minimum length, or check that the video has speech; with no
  transcript vidoc falls back to scene changes and says so.
- **Export failed** - the card shows the ffmpeg error. Unusual containers are re-encoded to
  h264/aac, so a corrupt or DRM-protected file fails with a plain message.

## Tests

```bash
docker build -t vidoc -f clips/Dockerfile .
docker run --rm --entrypoint bash vidoc -c 'bash tools/run_tests.sh clips'
```

The Playwright checks `clips/tests/clips_ui_test.py` and `clips/tests/ui_install_test.py` run
against a live instance: `VIDOC_URL=http://127.0.0.1:8010 webtest run clips/tests/clips_ui_test.py`.
The image bundles a 19s demo (`samples/demo.mp4`) served at `/sample.mp4`, so no external
video is needed.

Licence: MIT (see `LICENSE` at the repo root). Third-party components and their licences for
this image: [THIRD_PARTY.md](THIRD_PARTY.md).

The sibling product that turns the same recording into a written runbook is
[vidoc-docs](../docs/README.md); the shared library is `../core/vidoc_core`.
