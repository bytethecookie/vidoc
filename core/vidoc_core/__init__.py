"""vidoc_core: the shared library behind vidoc (Clips) and vidoc-docs (Documentation).

Nothing here may import a product package (see core/tests/test_layering.py).
"""
from __future__ import annotations

from pathlib import Path

from .settings_base import BaseSettings

#: the CSS, JS and page shell both products serve at /static/core
CORE_STATIC = Path(__file__).with_name("static")

__all__ = ["BaseSettings", "CORE_STATIC"]
