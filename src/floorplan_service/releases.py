"""The service's only door to the pipeline: `preprocessing/deploy/release.py`.

Nothing here imports pipeline code. release.py already enforces what makes a
run a release -- code fingerprint, adapter content digest, the prompt the
adapter was trained on, and a postflight read of the run's own config -- so a
second definition in this repository could only disagree with it.

Two process-boundary facts shape the code:
  - The verdict is read from release.py's `--out` file, never its stdout.
    Importing the pipeline prints third-party warnings to stdout, so stdout is
    not valid JSON.
  - A run lasts hours and the pipeline logs verbosely, so console output goes
    to a file, not to memory.
"""

import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from .process import run_logged

VERDICT_FILE = "verdict.json"
LOG_FILE = "release.log"
RUN_DIR = "run"
LOG_TAIL_BYTES = 2000

# A ceiling, not an expectation. The longest run measured is 3 h 27 m for 48
# pages, and the pipeline's RAM caps a run near 100 pages, so a healthy run
# stays far below this. What it buys is an end: without it a wedged pipeline
# holds the single worker for as long as the service runs.
DEFAULT_RUN_TIMEOUT_SECONDS = 12 * 60 * 60

# The pinned submodule is read-only to this repository. Without this, every run
# writes __pycache__ into it and git reports the submodule as modified.
NO_BYTECODE_ENV = {"PYTHONDONTWRITEBYTECODE": "1"}

# The pipeline announces each step with print() (`_print_step`), and print() to
# a file is block-buffered: a step header would reach the log only once kilobytes
# of later output had piled up behind it. `progress.read` reports the current
# step from those headers, so the console is written through as it is produced.
# release.py hands its environment on to main.py, so this reaches the pipeline.
UNBUFFERED_ENV = {"PYTHONUNBUFFERED": "1"}


class Flag:
    """Every release.py flag this service passes -- its whole contract with the
    pinned submodule, so a test can hold the pin to it."""

    ADAPTER_ROOT = "--adapter-root"
    CHECK = "--check"
    INPUT = "--input"
    OUTPUT = "--output"
    OUT = "--out"

    @classmethod
    def all(cls) -> List[str]:
        return [value for name, value in vars(cls).items() if name.isupper()]


@dataclass(frozen=True)
class ReleaseResult:
    """What release.py reported.

    `verdict` is set whenever release.py got far enough to judge: a failed
    preflight or postflight carries one. It is None when the pipeline itself
    died, and then `log_tail` is the only explanation there is.
    """

    exit_code: int
    verdict: Optional[Dict[str, Any]]
    log_tail: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


class ReleaseCli:
    def __init__(
        self,
        script: Path,
        adapter_root: Path,
        python: str = sys.executable,
        timeout: float = DEFAULT_RUN_TIMEOUT_SECONDS,
    ):
        self._script = script
        self._adapter_root = adapter_root
        self._python = python
        self._timeout = timeout

    def check(self) -> ReleaseResult:
        """Preflight only: code, adapter content, recall band. No GPU, no run."""
        with tempfile.TemporaryDirectory() as scratch:
            return self._invoke([Flag.CHECK], Path(scratch))

    def run(self, input_dir: Path, workdir: Path) -> ReleaseResult:
        """Preflight, run, postflight. Output lands in `workdir`/run."""
        return self._invoke(
            [Flag.INPUT, str(input_dir), Flag.OUTPUT, str(workdir / RUN_DIR)], workdir
        )

    def _invoke(self, args: List[str], workdir: Path) -> ReleaseResult:
        """Run release.py and report what it said.

        A timeout raises rather than returning: there is no exit code and no
        verdict to report, and JobRunner already turns a raising release into
        a failed job carrying the reason.
        """
        verdict_path = workdir / VERDICT_FILE
        log_path = workdir / LOG_FILE
        argv = [
            self._python,
            str(self._script),
            Flag.ADAPTER_ROOT, str(self._adapter_root),
            *args,
            Flag.OUT, str(verdict_path),
        ]
        exit_code = run_logged(
            argv,
            log_path,
            env={**os.environ, **NO_BYTECODE_ENV, **UNBUFFERED_ENV},
            timeout=self._timeout,
            what="the release",
        )
        verdict = _read_verdict(verdict_path)
        return ReleaseResult(
            exit_code=exit_code,
            verdict=verdict,
            log_tail=None if verdict is not None else _tail(log_path),
        )


def _read_verdict(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    return json.loads(path.read_text())


def _tail(path: Path) -> str:
    data = path.read_bytes()[-LOG_TAIL_BYTES:]
    return data.decode("utf-8", errors="replace")
