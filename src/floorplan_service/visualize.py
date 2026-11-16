"""The second half of a job: the run's own pictures.

`preprocessing/scripts/visualize_bbox.py` has always been able to draw a run.
Nothing ever called it, so every run finished with annotations no one could
look at. This module is the caller.

It is shaped like `releases.ReleaseCli` and for the same reason: the script
imports `preprocessing_annotations`, and this service never imports pipeline
code. A subprocess keeps that boundary intact and keeps the pipeline's stack
out of the API process.

Two facts about the script shape the code:
  - It exits 1 when `images/` or the annotation directory is missing or empty,
    which is a normal outcome for a run whose pages were all skipped. Those
    are checked here first and reported as skipped, so an ordinary run does
    not look like a broken one.
  - It imports the pipeline package at module scope, so PYTHONPATH must carry
    the pipeline's `src/`. Without it the script fails at import, before it
    has parsed a single argument.
"""

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from .process import run_logged

logger = logging.getLogger(__name__)

LOG_FILE = "visualize.log"
LOG_TAIL_BYTES = 2000

# Drawing is CPU work over a run that is already on disk: no model, no GPU.
# Half an hour covers the largest run the pipeline's RAM allows, and ends a
# script that has stopped making progress instead of holding the worker.
DEFAULT_DRAW_TIMEOUT_SECONDS = 30 * 60

# What the script reads and writes inside a run directory
# (preprocessing/scripts/visualize_bbox.py).
IMAGES_DIR = "images"
ANNOTATIONS_DIR = "processed_annotations"
OUTPUT_DIR = "visualizations"


class Flag:
    """Every visualize_bbox.py flag this service passes."""

    INPUT = "--input"


@dataclass(frozen=True)
class VisualizationResult:
    """Three outcomes, not two.

    `ok` means pictures were drawn. `skipped` means there was nothing to draw
    -- a run whose every page was skipped is not a failure. `error` means the
    script ran and failed, which leaves the job successful and its detections
    intact: the pictures are a view of the result, never the result.
    """

    ok: bool
    exit_code: Optional[int] = None
    skipped: Optional[str] = None
    error: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "exit_code": self.exit_code,
            "skipped": self.skipped,
            "error": self.error,
        }


class VisualizeCli:
    def __init__(
        self,
        script: Path,
        pipeline_src: Path,
        python: str = sys.executable,
        timeout: float = DEFAULT_DRAW_TIMEOUT_SECONDS,
    ):
        self._script = script
        self._pipeline_src = pipeline_src
        self._python = python
        self._timeout = timeout

    def run(self, run_dir: Path, workdir: Path) -> VisualizationResult:
        """Draw `run_dir`, writing PNGs under `run_dir`/visualizations.

        The console log goes to `workdir`/visualize.log, beside release.log.
        """
        empty = self._nothing_to_draw(run_dir)
        if empty is not None:
            logger.info("visualization skipped: %s", empty)
            return VisualizationResult(ok=False, skipped=empty)

        log_path = workdir / LOG_FILE
        argv = [self._python, str(self._script), Flag.INPUT, str(run_dir)]
        exit_code = run_logged(
            argv,
            log_path,
            env=self._env(),
            timeout=self._timeout,
            what="the visualizer",
        )
        if exit_code == 0:
            return VisualizationResult(ok=True, exit_code=0)
        return VisualizationResult(ok=False, exit_code=exit_code, error=_tail(log_path))

    def _env(self) -> Dict[str, str]:
        """The pipeline's src/ on PYTHONPATH, prepended rather than assigned.

        The script's `preprocessing_annotations` import is resolved from here.
        In a checkout the package may already be installed; in the container it
        is not, and only this makes the script runnable at all.
        """
        env = dict(os.environ)
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            f"{self._pipeline_src}{os.pathsep}{existing}" if existing else str(self._pipeline_src)
        )
        # The pinned submodule is read-only to this repository; without this
        # every run dirties it with __pycache__.
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    @staticmethod
    def _nothing_to_draw(run_dir: Path) -> Optional[str]:
        """Why the script would exit 1, in the service's words -- or None."""
        for name, pattern in ((IMAGES_DIR, "*"), (ANNOTATIONS_DIR, "*.json")):
            directory = run_dir / name
            if not directory.is_dir():
                return f"{name}/ is missing from the run"
            if not any(path.is_file() for path in directory.glob(pattern)):
                return f"{name}/ is empty"
        return None


def _tail(path: Path) -> str:
    data = path.read_bytes()[-LOG_TAIL_BYTES:]
    return data.decode("utf-8", errors="replace")
