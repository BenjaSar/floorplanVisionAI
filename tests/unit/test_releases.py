import json
import sys

import pytest

from floorplan_service.process import ProcessTimeout
from floorplan_service.releases import (
    DEFAULT_RUN_TIMEOUT_SECONDS,
    LOG_FILE,
    LOG_TAIL_BYTES,
    RUN_DIR,
    VERDICT_FILE,
    Flag,
    ReleaseCli,
)

# A real subprocess, not a mock: the behaviour under test IS the process
# boundary -- argv going out, exit code and a verdict file coming back. The stub
# prints non-JSON to stdout the way the real pipeline's imports do.
STUB = '''
import argparse, json, os, sys
from pathlib import Path

parser = argparse.ArgumentParser()
for flag in json.loads(Path(__file__).with_name("flags.json").read_text()):
    parser.add_argument(flag, nargs="?", const=True)
args = parser.parse_args()
plan = json.loads(Path(__file__).with_name("plan.json").read_text())

print("WARNING: third-party import noise that is not json")
if plan["stderr"]:
    print(plan["stderr"], file=sys.stderr)
if plan["verdict"] is not None:
    Path(args.out).write_text(json.dumps({
        **plan["verdict"],
        "argv": sys.argv[1:],
        "no_bytecode": os.environ.get("PYTHONDONTWRITEBYTECODE"),
        "unbuffered": os.environ.get("PYTHONUNBUFFERED"),
    }))
sys.exit(plan["exit"])
'''


@pytest.fixture
def stub(tmp_path):
    script = tmp_path / "release.py"
    script.write_text(STUB)
    (tmp_path / "flags.json").write_text(json.dumps(Flag.all()))

    def plan(exit_code=0, verdict=None, stderr=""):
        (tmp_path / "plan.json").write_text(
            json.dumps({"exit": exit_code, "verdict": verdict, "stderr": stderr})
        )
        return ReleaseCli(script, tmp_path / "adapters", python=sys.executable)

    return plan


def test_check_passes_the_flags_release_py_expects_and_reads_the_verdict_file(stub):
    result = stub(verdict={"ok": True})
    outcome = result.check()
    assert outcome.ok and outcome.exit_code == 0
    argv = outcome.verdict["argv"]
    assert Flag.CHECK in argv
    assert argv[argv.index(Flag.ADAPTER_ROOT) + 1].endswith("adapters")
    assert Flag.INPUT not in argv


def test_stdout_noise_does_not_break_verdict_parsing(stub):
    # The stub prints a non-JSON warning to stdout; a reader of stdout would raise.
    assert stub(verdict={"ok": True}).check().verdict["ok"] is True


def test_the_release_subprocess_cannot_write_bytecode_into_the_pinned_checkout(stub):
    assert stub(verdict={"ok": True}).check().verdict["no_bytecode"] == "1"


def test_the_release_console_is_written_through_so_step_headers_reach_the_log(stub, tmp_path):
    """progress.read reports the step from printed headers; a buffered print arrives late."""
    workdir = tmp_path / "job"
    workdir.mkdir()
    assert stub(verdict={"ok": True}).run(tmp_path / "pdfs", workdir).verdict["unbuffered"] == "1"


def test_run_directs_output_and_verdict_into_the_job_directory(stub, tmp_path):
    workdir = tmp_path / "job"
    workdir.mkdir()
    outcome = stub(verdict={"ok": True}).run(tmp_path / "pdfs", workdir)
    argv = outcome.verdict["argv"]
    assert argv[argv.index(Flag.INPUT) + 1] == str(tmp_path / "pdfs")
    assert argv[argv.index(Flag.OUTPUT) + 1] == str(workdir / RUN_DIR)
    assert argv[argv.index(Flag.OUT) + 1] == str(workdir / VERDICT_FILE)
    assert (workdir / VERDICT_FILE).exists() and (workdir / LOG_FILE).exists()


def test_a_failed_release_check_keeps_its_verdict_and_needs_no_log(stub):
    failing = {"ok": False, "checks": {"adapter": {"ok": False}}}
    outcome = stub(exit_code=1, verdict=failing).check()
    assert not outcome.ok and outcome.exit_code == 1
    assert outcome.verdict["checks"]["adapter"]["ok"] is False
    assert outcome.log_tail is None


def test_a_dead_pipeline_has_no_verdict_and_explains_itself_from_the_log(stub, tmp_path):
    workdir = tmp_path / "job"
    workdir.mkdir()
    outcome = stub(exit_code=137, stderr="CUDA out of memory").run(tmp_path, workdir)
    assert outcome.exit_code == 137 and outcome.verdict is None
    assert "CUDA out of memory" in outcome.log_tail


def test_the_log_tail_is_bounded_and_keeps_the_end(stub, tmp_path):
    workdir = tmp_path / "job"
    workdir.mkdir()
    flood = "x" * (LOG_TAIL_BYTES * 5) + "THE-ACTUAL-ERROR"
    outcome = stub(exit_code=1, stderr=flood).run(tmp_path, workdir)
    assert len(outcome.log_tail) <= LOG_TAIL_BYTES
    assert "THE-ACTUAL-ERROR" in outcome.log_tail


def test_a_run_that_never_ends_is_killed_rather_than_held(tmp_path):
    """One worker, one card. A run with no end is every later job's problem."""
    script = tmp_path / "release.py"
    script.write_text("import time; time.sleep(600)")
    workdir = tmp_path / "job"
    workdir.mkdir()

    cli = ReleaseCli(script, tmp_path / "adapters", python=sys.executable, timeout=1)

    with pytest.raises(ProcessTimeout):
        cli.run(tmp_path / "pdfs", workdir)


def test_the_run_budget_is_a_ceiling_a_real_run_stays_far_below(stub, tmp_path):
    """The longest run measured is 3 h 27 m. The default must not bite it."""
    workdir = tmp_path / "job"
    workdir.mkdir()
    assert DEFAULT_RUN_TIMEOUT_SECONDS > 4 * 60 * 60
    assert stub(verdict={"ok": True}).run(tmp_path, workdir).ok
