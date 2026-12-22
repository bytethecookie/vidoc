from __future__ import annotations

import json
import os
import time

# The Clips product writes here; vidoc-docs passes its own path (VIDOC_DOCS_HISTORY).
DEFAULT_HISTORY = os.environ.get("VIDOC_HISTORY", "/data/vidoc-history.json")


def _path(path: str | None = None) -> str:
    target = path or DEFAULT_HISTORY
    directory = os.path.dirname(target)
    if directory:
        os.makedirs(directory, exist_ok=True)
    return target


def load(limit: int = 50, path: str | None = None) -> list[dict]:
    target = _path(path)
    if not os.path.exists(target):
        return []
    try:
        with open(target) as handle:
            entries = json.load(handle)
    except Exception:
        return []
    return entries[:limit]


def record(entry: dict, path: str | None = None) -> list[dict]:
    entries = load(path=path)
    entries.insert(0, entry)
    with open(_path(path), "w") as handle:
        json.dump(entries[:200], handle, indent=2)
    return entries[:200]


def remove(job_id: str, path: str | None = None) -> list[dict]:
    entries = [entry for entry in load(path=path) if entry.get("job") != job_id]
    with open(_path(path), "w") as handle:
        json.dump(entries, handle, indent=2)
    return entries


def timestamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M")
