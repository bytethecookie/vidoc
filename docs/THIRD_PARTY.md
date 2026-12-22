# Third-party components in the Documentation image (`vidoc-docs`)

vidoc-docs does not build any model or media engine itself; it drives the tools below.
Licences come from each package's `dist-info` metadata (`importlib.metadata`) and from
`/usr/share/doc/<package>/copyright` inside the image. Versions are the ones in the current
image; where a package declares no licence field, the upstream repository's licence is
listed.

## Python packages installed by `core/requirements.txt` + `docs/requirements.txt`

| package | version in the image | licence | used for |
|---|---|---|---|
| FastAPI | 0.162.2 | MIT | the web API |
| uvicorn[standard] | 0.54.0 | MIT | the server that runs the API |
| python-multipart | 0.0.33 | Apache-2.0 | parsing the upload form |
| Pillow | 13.0.0 | MIT-style (bundles libpng and zlib licence texts) | frames, grid stamping, crops |
| NumPy | 2.5.4 | BSD-3-Clause | frame differencing |
| opencv-python-headless | 5.0.0.93 | Apache-2.0 | region detection |
| faster-whisper | 1.2.1 | MIT | transcription on the CPU |
| pytesseract | 0.3.13 | Apache-2.0 | calling the Tesseract binary |
| reportlab | 5.1.0 | BSD-3-Clause (see its licence.txt) | PDF output |
| python-docx | 1.2.0 | MIT | DOCX output |

## Pulled in by those packages

| package | licence |
|---|---|
| ctranslate2 4.8.5 | MIT |
| huggingface_hub 2.4.0 | Apache-2.0 |
| tokenizers 0.23.3 | Apache-2.0 |
| onnxruntime 1.31.1 | MIT |
| av (PyAV) 19.0.2 | BSD-3-Clause (bundles its own libavcodec build) |
| lxml 6.1.3 | BSD-3-Clause |
| starlette 1.10.0, anyio 4.16.0, pydantic 2.14.3, pydantic-core 2.50.4, h11 0.16.0 | MIT |
| uvloop 0.23.0, watchfiles 1.3.0, httptools 0.9.0 | MIT, MIT, BSD-3-Clause |
| click 8.5.1, tqdm 4.70.1, PyYAML 6.0.3, protobuf 7.36.2, filelock 4.2.9, flatbuffers 25.12.19, fsspec 2026.9.0, packaging 26.3, python-dotenv 1.2.4, charset-normalizer 3.5.2 | BSD-3-Clause, MPL-2.0 AND MIT, MIT, BSD-3-Clause, BSD-3-Clause, Apache-2.0, BSD-3-Clause, BSD-3-Clause/Apache-2.0, MIT, MIT |

## System packages in the image

| package | version | licence | used for |
|---|---|---|---|
| ffmpeg / ffprobe | 7:7.1.5-0+deb13u1 | LGPL-3.0 (with GPL-2.0+ components) | keyframe sampling |
| tesseract-ocr (+ -eng, -osd) | 5.5.0-1+b1 (languages 4.1.0) | Apache-2.0 | OCR of the screenshots |
| nodejs | 22.23.4 (nodesource) | MIT (with ISC/BSD-licensed third-party parts) | the optional Claude/Codex/Gemini CLIs |
| fonts-dejavu-core | 2.37-8 | DejaVu: public-domain and Bitstream Vera-derived glyphs | pulled in by ffmpeg/tesseract |
| ca-certificates | 20250419+deb13u1 | MPL-2.0 (bundle) | TLS trust for CLI installs |
| curl | 8.14.1-2+deb13u7 | curl licence (MIT-like) + public domain parts | fetching CLI installs |

Base image: `python:3.12-slim` (Python's own PSF licence plus the Debian packages it ships).

## Models

- **Whisper weights** (`tiny`, `base`, ...) from OpenAI's Whisper release, MIT licensed,
  downloaded from Hugging Face on the first transcription and cached in the mounted volume
  (`HF_HOME=/data/huggingface`). vidoc-docs does not ship them.
- No face-detection model or other binary asset is vendored in this product; the YuNet model
  lives in the Clips product only.

## Optional CLIs you install yourself

`../core/vidoc_core/auth.py` can install and sign in to `@anthropic-ai/claude-code`,
`@openai/codex` or `@google/gemini-cli` into the `/opt/cli` volume. Those are **separate
products owned by their vendors**, under their own terms and with their own accounts;
vidoc-docs only pipes a prompt to the command you configure. They are never bundled in the
image and never installed automatically. Check each vendor's terms before using a consumer
subscription this way.

Licence of vidoc-docs itself: MIT, see `LICENSE` at the repo root.
