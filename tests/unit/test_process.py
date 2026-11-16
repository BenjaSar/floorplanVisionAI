"""run_logged against real processes.

Real subprocesses, not mocks: what is under test is a process boundary and a
signal, and neither survives being faked. The group-kill test is the one that
matters -- `release.py` spawns `main.py`, and `main.py` is what holds the GPU.
"""

import os
import subprocess
import sys
import time

import pytest

from floorplan_service.process import ProcessTimeout, run_logged

# Writes its own pid, then outlives any budget.
SLEEPER = """
import os, sys, time
from pathlib import Path
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(600)
"""

# What release.py does: start the real worker, then wait on it. Killing only
# this process leaves the worker running.
PARENT_OF_A_SLEEPER = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])
child.wait()
"""

GRACE_SECONDS = 5


def _script(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(body)
    return path


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_until_dead(pid: int) -> bool:
    deadline = time.monotonic() + GRACE_SECONDS
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_the_exit_code_comes_back_and_the_console_is_in_the_log(tmp_path):
    script = _script(tmp_path, "noisy.py", "import sys; print('hello'); sys.exit(3)")
    log = tmp_path / "out.log"

    exit_code = run_logged(
        [sys.executable, str(script)], log, env=dict(os.environ), timeout=30, what="x"
    )

    assert exit_code == 3
    assert "hello" in log.read_text()


def test_stderr_lands_in_the_same_log_as_stdout(tmp_path):
    script = _script(tmp_path, "err.py", "import sys; print('boom', file=sys.stderr)")
    log = tmp_path / "out.log"

    run_logged([sys.executable, str(script)], log, env=dict(os.environ), timeout=30, what="x")

    assert "boom" in log.read_text()


def test_a_child_that_overruns_its_budget_raises_and_is_killed(tmp_path):
    pid_file = tmp_path / "pid"
    script = _script(tmp_path, "sleeper.py", SLEEPER)

    with pytest.raises(ProcessTimeout) as raised:
        run_logged(
            [sys.executable, str(script), str(pid_file)],
            tmp_path / "out.log",
            env=dict(os.environ),
            timeout=1,
            what="the release",
        )

    assert not _alive(int(pid_file.read_text()))
    assert raised.value.seconds == 1
    assert raised.value.what == "the release"


def test_the_timeout_message_names_the_budget_and_no_server_path(tmp_path):
    """It reaches the HTTP client as a job's `error`."""
    script = _script(tmp_path, "sleeper.py", SLEEPER)

    with pytest.raises(ProcessTimeout) as raised:
        run_logged(
            [sys.executable, str(script), str(tmp_path / "pid")],
            tmp_path / "out.log",
            env=dict(os.environ),
            timeout=1,
            what="the release",
        )

    message = str(raised.value)
    assert "the release" in message and "1s" in message
    assert str(tmp_path) not in message


def test_a_grandchild_dies_with_its_parent(tmp_path):
    """The pipeline is a grandchild of this service, and it holds the card.

    Kill only the direct child and the runner believes the GPU is free while
    the pipeline is still on it -- the queue moves on and two runs share one
    T4.
    """
    pid_file = tmp_path / "pid"
    sleeper = _script(tmp_path, "sleeper.py", SLEEPER)
    parent = _script(tmp_path, "parent.py", PARENT_OF_A_SLEEPER)

    with pytest.raises(ProcessTimeout):
        run_logged(
            [sys.executable, str(parent), str(sleeper), str(pid_file)],
            tmp_path / "out.log",
            env=dict(os.environ),
            timeout=2,
            what="the release",
        )

    grandchild = int(pid_file.read_text())
    assert _wait_until_dead(grandchild), "the pipeline outlived the release that started it"


def test_a_child_that_exits_just_as_the_budget_expires_still_raises(tmp_path, monkeypatch):
    """The kill races the exit. Losing that race is not a crash."""
    script = _script(tmp_path, "quick.py", "pass")

    real_wait = subprocess.Popen.wait

    def wait_that_always_times_out(self, timeout=None):
        if timeout is not None:
            real_wait(self)  # let it finish, then claim it did not
            raise subprocess.TimeoutExpired(self.args, timeout)
        return real_wait(self)

    monkeypatch.setattr(subprocess.Popen, "wait", wait_that_always_times_out)

    with pytest.raises(ProcessTimeout):
        run_logged(
            [sys.executable, str(script)],
            tmp_path / "out.log",
            env=dict(os.environ),
            timeout=5,
            what="the visualizer",
        )


def test_the_environment_given_is_the_environment_the_child_sees(tmp_path):
    script = _script(
        tmp_path, "env.py", "import os, sys; sys.exit(0 if os.environ.get('MARK') == 'yes' else 1)"
    )

    exit_code = run_logged(
        [sys.executable, str(script)],
        tmp_path / "out.log",
        env={**os.environ, "MARK": "yes"},
        timeout=30,
        what="x",
    )

    assert exit_code == 0
