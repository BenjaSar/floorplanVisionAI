"""The service reaches the pipeline only through release.py.

An import of pipeline internals would let this service change pipeline behaviour
without moving `code_fingerprint`, which is what the pinned recall band and the
release's preflight are measured against.
"""

import ast
from pathlib import Path

import floorplan_service

PIPELINE_PACKAGE = "preprocessing_annotations"
SERVICE_SOURCES = sorted(Path(floorplan_service.__file__).parent.rglob("*.py"))


def _imported_modules(source: str):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def test_the_scan_actually_covers_the_service():
    # A glob that matched nothing would let the real check below pass vacuously.
    assert len(SERVICE_SOURCES) >= 5


def test_no_service_module_imports_the_pipeline():
    offenders = {
        str(path.name): module
        for path in SERVICE_SOURCES
        for module in _imported_modules(path.read_text())
        if module.split(".")[0] == PIPELINE_PACKAGE
    }
    assert not offenders, f"pipeline internals imported: {offenders}"
