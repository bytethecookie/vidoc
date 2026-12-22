"""Clips CLI: `python -m vidoc.cli <video> -o out` finds and writes short clips.

`--mode` is gone: this package does Clips only. Documentation lives in
`python -m vidoc_docs.cli`.
"""
from __future__ import annotations

import argparse

from vidoc_core.settings_base import PROVIDERS

from .clips import run_clips
from .server import default_port
from .settings import load


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vidoc",
        description="Find, cut, caption and reframe short clips from a long video")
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
    parser.add_argument("--clips", type=int, default=5, help="how many clips to find")
    parser.add_argument("--clip-min", type=float, default=20.0)
    parser.add_argument("--clip-max", type=float, default=90.0)
    parser.add_argument("--brief", default="", help="what kind of moments you want, e.g. 'funny' or 'key advice'")
    parser.add_argument("--names-terms", dest="names_terms", help="Whisper spelling hint for proper nouns")
    parser.add_argument("--whisper", dest="whisper_model", help="tiny|base|small|none")
    parser.add_argument("--fps", type=float, dest="sample_fps")
    parser.add_argument("--chunk-chars", type=int, dest="clip_chunk_chars")
    parser.add_argument("--accent", dest="caption_accent")
    args = parser.parse_args(argv)

    if args.serve:
        import uvicorn
        uvicorn.run("vidoc.server:app", host="0.0.0.0", port=args.port or default_port())
        return 0

    if not args.video:
        parser.error("a video file is required (or use --serve for the web UI)")

    settings = load(args.settings)
    for key in ("provider", "model", "api_key", "base_url", "ollama_url", "cli_command",
                "whisper_model", "sample_fps", "names_terms", "clip_chunk_chars", "caption_accent"):
        value = getattr(args, key)
        if value is not None:
            setattr(settings, key, value)

    params = {"count": args.clips, "min_len": args.clip_min, "max_len": args.clip_max, "brief": args.brief}
    result = run_clips(args.video, args.out, settings, params,
                       progress_cb=lambda stage, percent: print(f"{stage} ({percent}%)", flush=True))
    for clip in result["clips"]:
        print(f"{clip['score']:>3}  {clip['start']:>6.1f}s-{clip['end']:>6.1f}s  {clip['title']}  [{clip['source']}]")
    for warning in result["warnings"]:
        print(f"warning: {warning}")
    print(f"clips={len(result['clips'])} transcript_segments={result['segments']} out={args.out}/clips/thumbs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
