"""The split is real only if the imports obey it.

Rules:
  vidoc_core imports nothing from vidoc or vidoc_docs.
  vidoc (Clips) imports vidoc_core only.
  vidoc_docs (Documentation) imports vidoc_core only.
  vidoc and vidoc_docs never import each other.
  vidoc_mcp (the agent service) talks to the apps over HTTP and imports none of them.
  The temporary combined app (integration/) is gone and nothing may import it.

The scan covers whichever product packages are on disk, so the same test runs inside a
Clips-only image and inside a Documentation-only image.
"""
from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent

SOURCE_DIRS = {
    "core/vidoc_core": "vidoc_core",
    "clips/vidoc": "vidoc",
    "docs/vidoc_docs": "vidoc_docs",
    "agent/vidoc_mcp": "vidoc_mcp",
}

FORBIDDEN = {
    "vidoc_core": {"vidoc", "vidoc_docs", "vidoc_mcp", "integration"},
    "vidoc": {"vidoc_docs", "vidoc_mcp", "integration"},
    "vidoc_docs": {"vidoc", "vidoc_mcp", "integration"},
    "vidoc_mcp": {"vidoc_core", "vidoc", "vidoc_docs", "integration"},
}


def present_dirs():
    return {directory: product for directory, product in SOURCE_DIRS.items()
            if (REPO / directory).is_dir()}


def source_files():
    for directory, product in present_dirs().items():
        for path in (REPO / directory).rglob("*.py"):
            yield path, product


def imported_products(path: Path, product: str) -> set[str]:
    """Every product package a file imports, absolute or relative."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import: stays inside the same package
                found.add(product)
            elif node.module:
                found.add(node.module.split(".")[0])
    return found & {"vidoc_core", "vidoc", "vidoc_docs", "vidoc_mcp", "integration"}


def violations() -> list[tuple[str, str]]:
    return sorted({(str(path.relative_to(REPO)), other)
                   for path, product in source_files()
                   for other in imported_products(path, product) - {product}
                   if other in FORBIDDEN[product]})


class LayeringTests(unittest.TestCase):
    def test_every_package_on_disk_is_scanned(self):
        scanned = {product for _, product in source_files()}
        self.assertEqual(scanned, set(present_dirs().values()))
        self.assertIn("vidoc_core", scanned)

    def test_the_combined_app_is_gone(self):
        self.assertFalse((REPO / "integration").exists())
        offenders = [(str(path.relative_to(REPO)), other) for path, product in source_files()
                     for other in imported_products(path, product) if other == "integration"]
        self.assertEqual(offenders, [], "something still imports the deleted combined app")

    def test_core_imports_nothing_from_the_products(self):
        offenders = [(str(path.relative_to(REPO)), other) for path, product in source_files()
                     if product == "vidoc_core"
                     for other in imported_products(path, product) - {product}]
        self.assertEqual(offenders, [], "vidoc_core must not import a product package")

    def test_clips_imports_only_core(self):
        offenders = sorted((str(path.relative_to(REPO)), other) for path, product in source_files()
                          if product == "vidoc"
                          for other in imported_products(path, product) - {"vidoc", "vidoc_core"})
        self.assertEqual(offenders, [], "vidoc may import only vidoc_core")

    def test_docs_imports_only_core(self):
        offenders = sorted((str(path.relative_to(REPO)), other) for path, product in source_files()
                          if product == "vidoc_docs"
                          for other in imported_products(path, product) - {"vidoc_docs", "vidoc_core"})
        self.assertEqual(offenders, [], "vidoc_docs may import only vidoc_core")

    def test_products_never_import_each_other(self):
        for path, product in source_files():
            if product in ("vidoc", "vidoc_docs"):
                other = "vidoc_docs" if product == "vidoc" else "vidoc"
                self.assertNotIn(other, imported_products(path, product),
                                 f"{path.relative_to(REPO)} imports {other}")

    def test_no_rule_breaks_anywhere(self):
        self.assertEqual(violations(), [])

    def test_each_product_uses_the_shared_core(self):
        for product in ("vidoc", "vidoc_docs"):
            if not any(p == product for _, p in source_files()):
                continue
            seen = {other for path, own in source_files() if own == product
                    for other in imported_products(path, own)}
            self.assertIn("vidoc_core", seen, f"{product} uses nothing from the core")

    def test_scanner_ignores_stdlib_and_third_party(self):
        self.assertNotIn("os", imported_products(REPO / "core/vidoc_core/history.py", "vidoc_core"))
        self.assertNotIn("fastapi", imported_products(REPO / "core/vidoc_core/web.py", "vidoc_core"))
        self.assertTrue(sys.stdlib_module_names)


if __name__ == "__main__":
    unittest.main()
