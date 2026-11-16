"""Running a child process that may outlive its welcome.

Both adapters in this service launch a long subprocess and send its console to
a file. Neither used to bound it. One pipeline run fills the GPU and the runner
has a single worker, so one wedged subprocess stops every job that follows it,
for as long as the service stays up.

Killing the direct child is not enough. `release.py` spawns `main.py`, and
`main.py` is what holds the card. Kill only the parent and the service believes
the GPU is free while the pipeline is still on it -- the queue moves on and two
runs share one T4. So the child gets its own process group and the whole group
is killed.
"""

import logging
import os
import signal
import subprocess
from pathlib import Path
from typing import Dict, List

logger = logging.getLogger(__name__)


class ProcessTimeout(RuntimeError):
    """A child exceeded its budget. It and everything it started are dead.

    The message names the budget and nothing else: it reaches the HTTP client
    as a job's `error`, and a server path does not belong there.
    """

    def __init__(self, what: str, seconds: float):
        super().__init__(
            f"{what} exceeded its {seconds:g}s budget; "
            "it and every process it started were killed"
        )
        self.what = what
        self.seconds = seconds


def run_logged(
    argv: List[str],
    log_path: Path,
    env: Dict[str, str],
    timeout: float,
    what: str,
) -> int:
    """Run `argv` with its console going to `log_path`. Return its exit code.

    Raises ProcessTimeout if it does not finish inside `timeout` seconds.
    """
    with open(log_path, "wb") as log:
        process = subprocess.Popen(
            argv,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,
        )
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            logger.error("%s exceeded %gs; killing its process group", what, timeout)
            _kill_group(process)
            raise ProcessTimeout(what, timeout) from None


def _kill_group(process: subprocess.Popen) -> None:
    """SIGKILL the child's whole process group, then reap the child.

    Not SIGTERM first: the budget has already expired, and the pipeline
    installs no handler that would make a polite signal land any sooner.
    """
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        # It exited between the timeout and the signal, or it is no longer
        # ours to signal. Either way there is nothing left to kill.
        pass
    process.wait()
