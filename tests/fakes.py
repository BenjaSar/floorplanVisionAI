"""Test doubles for the two subprocess adapters, and nothing else.

The rule this file is held to: **no fake API, no fake results.** Routes are
exercised through the production `create_app`, and a run's output is real
files on disk read by the real `results` module. What is doubled here is the
process boundary only -- `ReleaseCli` and `VisualizeCli` -- because the real
ones start a 3.5-hour GPU run.

The subprocess contract itself is not tested here. It is tested once, without
doubles, against stub scripts: `unit/test_releases.py` and
`unit/test_visualize.py`. These doubles exist so `JobRunner`'s own logic --
status mapping, queue order, and which runs get drawn -- is testable without
re-testing that contract.

A double records; the test asserts. Nothing in this file raises on a
condition the test should be judging: `JobRunner._execute` catches every
exception a release raises and turns it into job state, so an assertion here
would be swallowed and reported as a failed job.
"""

import threading
from pathlib import Path
from typing import Optional

from floorplan_service.releases import ReleaseResult
from floorplan_service.visualize import VisualizationResult

WAIT_SECONDS = 10
BATCH = "batch"  # the one input directory the `settings` fixture creates


class FakeRelease:
    """Stands in for ReleaseCli. Never starts a process, never touches a GPU.

    `gate` holds a run open until the test releases it; `started` tells the
    test the run has begun, so ordering is asserted without sleeping.
    """

    def __init__(
        self,
        check_result: Optional[ReleaseResult] = None,
        run_result: Optional[ReleaseResult] = None,
        raises: Optional[Exception] = None,
        gate: Optional[threading.Event] = None,
    ):
        self.check_result = check_result or ReleaseResult(0, {"ok": True})
        self.run_result = run_result or ReleaseResult(0, {"ok": True})
        self.raises = raises
        self.gate = gate
        self.started = threading.Event()
        self.calls = []
        self.gate_timed_out = False

    def check(self) -> ReleaseResult:
        return self.check_result

    def run(self, input_dir, workdir) -> ReleaseResult:
        self.calls.append((input_dir, workdir))
        self.started.set()
        if self.gate is not None:
            # Recorded, not asserted: this runs in a worker thread whose every
            # exception JobRunner turns into job state, so an assertion here
            # would surface as a failed job rather than a failed test.
            self.gate_timed_out = not self.gate.wait(WAIT_SECONDS)
        if self.raises is not None:
            raise self.raises
        return self.run_result


class FakeVisualizer:
    """Stands in for VisualizeCli. Never starts a process.

    `calls` records the run directory it was asked to draw, so a test can
    assert that a run was -- or was not -- drawn at all.
    """

    def __init__(
        self,
        result: Optional[VisualizationResult] = None,
        raises: Optional[Exception] = None,
    ):
        self.result = result or VisualizationResult(ok=True, exit_code=0)
        self.raises = raises
        self.calls = []

    def run(self, run_dir: Path, workdir: Path) -> VisualizationResult:
        self.calls.append((run_dir, workdir))
        if self.raises is not None:
            raise self.raises
        return self.result
