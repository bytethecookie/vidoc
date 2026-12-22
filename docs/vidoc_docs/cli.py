"""Documentation CLI: `python -m vidoc_docs.cli <video> -o out` writes a document.

Flags are the documentation ones from the old combined CLI, minus `--mode`.
"""
from __future__ import annotations

import argparse

from vidoc_core.settings_base import PROVIDERS

from .doc import DOC_TYPES
from .pipeline import run
from .server import default_port
from .settings import load


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vidoc-docs",
                                     description="Turn a video into documentation (quickstart, runbook, ...)")
    parser.add_argument("video", nargs="?", help="path to mp4/webm/mkv")
    parser.add_argument("--serve", action="store_true", help="run the web UI")
    parser.add_argument("--port", type=int, help="web UI port")
    parser.add_argument("-o", "--out", default="out", help="output directory")
    parser.add_argument("--settings", help="path to the settings JSON file")
    parser.add_argument("--provider", choices=PROVIDERS)
    parser.add_argument("--model")
    parser.add_argument("--api-key")
    parser.add_argument("--base-url")
    parser.add_argument("--ollama-url")
    parser.add_argument("--cli", dest="cli_command")
    parser.add_argument("--doc-type", choices=sorted(DOC_TYPES))
    parser.add_argument("--title")
    parser.add_argument("--style", help="free-text brief for how the document should read")
    parser.add_argument("--whisper", dest="whisper_model", help="tiny|base|small|none")
    parser.add_argument("--padding", type=float)
    parser.add_argument("--crop-mode", choices=["crop", "highlight"], dest="crop_mode")
    parser.add_argument("--fps", type=float, dest="sample_fps")
    parser.add_argument("--max-frames", type=int)
    parser.add_argument("--vision", action="store_true")
    parser.add_argument("--formats", nargs="*", choices=["markdown", "html", "pdf", "docx"])
    args = parser.parse_args(argv)

    if args.serve:
        import uvicorn
        uvicorn.run("vidoc_docs.server:app", host="0.0.0.0", port=args.port or default_port())
        return 0

    if not args.video:
        parser.error("a video file is required (or use --serve for the web UI)")

    settings = load(args.settings)
    for key in ("provider", "model", "api_key", "base_url", "ollama_url", "cli_command",
                "doc_type", "title", "style", "whisper_model", "padding", "sample_fps",
                "max_frames", "vision", "formats", "crop_mode"):
        value = getattr(args, key)
        if value is not None:
            setattr(settings, key, value)

    result = run(args.video, args.out, settings)
    print(f"frames={result['frames']} regions={result['regions']} "
          f"segments={result['transcript_segments']} steps={result['steps']} crops={result['crops']}")
    for format_name, path in result["outputs"].items():
        print(f"{format_name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
