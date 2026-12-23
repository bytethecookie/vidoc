"""Everything that can be set from the environment, read when it is needed."""
from __future__ import annotations

import os

DEFAULTS = {
    # how this container reaches the two apps
    "VIDOC_CLIPS_URL": "http://clips:8000",
    "VIDOC_DOCS_URL": "http://docs:8001",
    # how the user's computer reaches them: the only addresses agents are ever given
    "VIDOC_PUBLIC_CLIPS_URL": "http://localhost:8000",
    "VIDOC_PUBLIC_DOCS_URL": "http://localhost:8001",
    "VIDOC_PUBLIC_MCP_URL": "http://localhost:8002",
    # the optional shared folder: its path on the user's computer, and where it is mounted here
    "VIDOC_FOLDER": "",
    "VIDOC_FOLDER_MOUNT": "/videos",
    "VIDOC_MCP_DATA": "/data",
    "VIDOC_MAX_GB": "10",
    "VIDOC_ALLOWED_HOSTS": "",
    # a ComfyUI address: searches and documents wait while it is rendering
    "VIDOC_WAIT_FOR_COMFYUI": "",
    "VIDOC_STALL_MINUTES": "60",
}


def get(name: str) -> str:
    value = os.environ.get(name, "").strip() or DEFAULTS[name]
    return value.rstrip("/") if name.endswith("_URL") or name == "VIDOC_WAIT_FOR_COMFYUI" else value
