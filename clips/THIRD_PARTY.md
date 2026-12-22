# Third-party components in the Clips image (`vidoc`)

vidoc does not build any model or media engine itself; it drives the tools below. Licences
come from each package's `dist-info` metadata (`importlib.metadata`) and from
`/usr/share/doc/<package>/copyright` inside the image. Versions are the ones in the current
image; where a package declares no licence field, the upstream repository's licence is
listed.

## Python packages installed by `core/requirements.txt` + `clips/requirements.txt`

| package | version in the image | licence | used for |
|---|---|---|---|
| FastAPI | 0.168.4 | MIT | the web API |
| uvicorn[standard] | 0.58.0 | MIT | the server that runs the API |
| python-multipart | 0.0.33 | Apache-2.0 | parsing the upload form |
| Pillow | 13.0.0 | MIT-style (bundles libpng and zlib licence texts) | thumbnails and frame work |
| NumPy | 2.5.5 | BSD-3-Clause | audio arrays, frame differencing |
| opencv-python-headless | 5.1.0.95 | Apache-2.0 | YuNet face detection, scene analysis |
| faster-whisper | 1.2.1 | MIT | transcription on the CPU |

There are no Clips-only packages: ffmpeg and the vendored YuNet model are in the image, not
pip packages. Tesseract, reportlab and python-docx are **not** in this image (they belong to
vidoc-docs).

## Pulled in by those packages

| package | licence |
|---|---|
| ctranslate2 4.9.4 | MIT |
| huggingface_hub 2.4.0 | Apache-2.0 |
| tokenizers 0.23.3 | Apache-2.0 |
| onnxruntime 1.31.1 | MIT |
| av (PyAV) 19.0.2 | BSD-3-Clause (bundles its own libavcodec build) |
| starlette 1.10.0, anyio 4.16.0, pydantic 2.14.3, pydantic-core 2.50.4, h11 0.16.0 | MIT |
| uvloop 0.23.0, watchfiles 1.3.0, httptools 0.9.0 | MIT, MIT, BSD-3-Clause |
| click 8.5.1, tqdm 4.70.1, PyYAML 6.0.3, protobuf 7.36.2, filelock 4.2.9, flatbuffers 25.12.19, fsspec 2026.9.0, packaging 26.3, python-dotenv 1.2.4 | BSD-3-Clause, MPL-2.0 AND MIT, MIT, BSD-3-Clause, BSD-3-Clause, Apache-2.0, BSD-3-Clause, BSD-3-Clause/Apache-2.0, MIT |

## System packages in the image

| package | version | licence | used for |
|---|---|---|---|
| ffmpeg / ffprobe | 7:7.1.5-0+deb13u1 | LGPL-3.0 (with GPL-2.0+ components, e.g. the x264 encoder it links) | keyframes, clip cutting, previews, thumbnails |
| nodejs | 22.23.4 (nodesource) | MIT (with ISC/BSD-licensed third-party parts) | the optional Claude/Codex/Gemini CLIs |
| fonts-dejavu-core / fonts-dejavu-mono | 2.37-8 | DejaVu: public-domain and Bitstream Vera-derived glyphs | the fallback for scripts the caption font does not cover |
| ca-certificates | 20250419+deb13u1 | MPL-2.0 (bundle) | TLS trust for CLI installs |
| curl | 8.14.1-2+deb13u7 | curl licence (MIT-like) + public domain parts | fetching CLI installs |

Base image: `python:3.12-slim` (Python's own PSF licence plus the Debian packages it ships).

## Fonts

- **Montserrat ExtraBold** (`vidoc/static/fonts/Montserrat-ExtraBold.ttf`, SIL Open Font License
  1.1, Copyright 2024 The Montserrat.Git Project Authors) is vendored unmodified from
  github.com/JulietaUla/Montserrat. It draws the burned-in captions and the page headings. The
  licence is next to it in `Montserrat-OFL.txt`. SHA-256
  `d3ac6a843d3ba6d5cafd44cf39e437055c8aed7e261010f595f57d3c7b3e2c1b`.

## Models

- **Whisper weights** (`tiny`, `base`, ...) from OpenAI's Whisper release, MIT licensed,
  downloaded from Hugging Face on the first transcription and cached in the mounted volume
  (`HF_HOME=/data/huggingface`). vidoc does not ship them.
- **YuNet face detector** (`vidoc/models/face_detection_yunet_2023mar.onnx`, 232,589 bytes,
  MIT, Copyright (c) 2020 Shiqi Yu) is vendored in the repository so smart reframing works
  offline. It came from the OpenCV Zoo at pinned commit
  `f12e12798e8314f7c074a6656816c048dcc95b7a`; the SHA-256
  `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` is checked at load time
  and the file is refused if it does not match. Details in `vidoc/models/README.md`.
- `tests/assets/face-synthetic.jpg` (19 KB) is an AI-generated portrait of a person who does not
  exist, made locally with Z-Image-Turbo (Apache-2.0) and distributed under this repository's
  licence; see `vidoc/models/README.md` for the recipe. It exists only so the tests can prove
  the detector finds a human face. No real person's photograph is included.

## Optional CLIs you install yourself

`../core/vidoc_core/auth.py` can install and sign in to `@anthropic-ai/claude-code`,
`@openai/codex` or `@google/gemini-cli` into the `/opt/cli` volume. Those are **separate
products owned by their vendors**, under their own terms and with their own accounts; vidoc
only pipes a prompt to the command you configure. They are never bundled in the image and
never installed automatically. Check each vendor's terms before using a consumer
subscription this way.

Licence of vidoc itself: MIT, see `LICENSE` at the repo root.
