import threading
from typing import Optional

from floorplan_service.releases import ReleaseResult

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

    def check(self) -> ReleaseResult:
        return self.check_result

    def run(self, input_dir, workdir) -> ReleaseResult:
        self.calls.append((input_dir, workdir))
        self.started.set()
        if self.gate is not None:
            assert self.gate.wait(WAIT_SECONDS), "test never released the gate"
        if self.raises is not None:
            raise self.raises
        return self.run_result
