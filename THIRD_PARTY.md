# Third-party components

The two products share a core but ship different images, so their licences are listed
per product:

- **[clips/THIRD_PARTY.md](clips/THIRD_PARTY.md)** - ffmpeg, DejaVu fonts, faster-whisper,
  OpenCV, the vendored YuNet face model, FastAPI/uvicorn, Node and the optional CLIs.
- **[docs/THIRD_PARTY.md](docs/THIRD_PARTY.md)** - ffmpeg, Tesseract, faster-whisper, OpenCV,
  reportlab, python-docx, FastAPI/uvicorn, Node and the optional CLIs.

The MCP server (`agent/`) is part of the Clips image. It also uses the MCP Python SDK (MIT), httpx (BSD-3-Clause), Starlette (BSD-3-Clause) and
uvicorn (BSD-3-Clause).

Both images are built from `python:3.12-slim`. No model weights are shipped in either image
except the vendored YuNet detector in the Clips product. The optional Claude/Codex/Gemini
CLIs are separate products owned by their vendors; vidoc never bundles or auto-installs them.

vidoc itself is MIT licensed - see [LICENSE](LICENSE).
