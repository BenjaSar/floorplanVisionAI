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
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

VERDICT_FILE = "verdict.json"
LOG_FILE = "release.log"
RUN_DIR = "run"
LOG_TAIL_BYTES = 2000

# The pinned submodule is read-only to this repository. Without this, every run
# writes __pycache__ into it and git reports the submodule as modified.
NO_BYTECODE_ENV = {"PYTHONDONTWRITEBYTECODE": "1"}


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
    def __init__(self, script: Path, adapter_root: Path, python: str = sys.executable):
        self._script = script
        self._adapter_root = adapter_root
        self._python = python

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
        verdict_path = workdir / VERDICT_FILE
        log_path = workdir / LOG_FILE
        argv = [
            self._python,
            str(self._script),
            Flag.ADAPTER_ROOT, str(self._adapter_root),
            *args,
            Flag.OUT, str(verdict_path),
        ]
        with open(log_path, "wb") as log:
            completed = subprocess.run(
                argv,
                stdout=log,
                stderr=subprocess.STDOUT,
                env={**os.environ, **NO_BYTECODE_ENV},
                check=False,
            )
        verdict = _read_verdict(verdict_path)
        return ReleaseResult(
            exit_code=completed.returncode,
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
