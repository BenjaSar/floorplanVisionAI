"""VisualizeCli against a stand-in script.

The real visualize_bbox.py needs PIL, the pipeline package and a rendered
page; none of that is what this tests. What matters here is the contract with
whatever script is at the end of the subprocess: which arguments it is given,
which environment it inherits, and what each exit status means to a job.

The stand-in records its own argv and environment to RECORD_PATH, so the
assertions are about what the real script would actually receive.
"""

import json
import os
import sys
from pathlib import Path

import pytest

from floorplan_service.process import ProcessTimeout
from floorplan_service.visualize import DEFAULT_DRAW_TIMEOUT_SECONDS, LOG_FILE, VisualizeCli

RECORDER = """
import json, os, sys
from pathlib import Path

Path(os.environ["RECORD_PATH"]).write_text(json.dumps({
    "argv": sys.argv[1:],
    "pythonpath": os.environ.get("PYTHONPATH"),
    "dontwritebytecode": os.environ.get("PYTHONDONTWRITEBYTECODE"),
}))
print("recorded")
sys.exit(int(os.environ.get("EXIT_CODE", "0")))
"""


@pytest.fixture
def run_dir(tmp_path) -> Path:
    """A run directory holding the two things the script insists on."""
    run = tmp_path / "run"
    (run / "images").mkdir(parents=True)
    (run / "processed_annotations").mkdir(parents=True)
    (run / "images" / "page000.png").write_bytes(b"not really a png")
    (run / "processed_annotations" / "page000.json").write_text("{}")
    return run


@pytest.fixture
def workdir(tmp_path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


@pytest.fixture
def record_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "called.json"
    monkeypatch.setenv("RECORD_PATH", str(path))
    return path


@pytest.fixture
def script(tmp_path) -> Path:
    path = tmp_path / "recorder.py"
    path.write_text(RECORDER)
    return path


@pytest.fixture
def src(tmp_path) -> Path:
    return tmp_path / "pipeline" / "src"


def test_a_drawn_run_is_ok_and_logs_beside_the_release_log(
    run_dir, workdir, script, src, record_path
):
    result = VisualizeCli(script, src, python=sys.executable).run(run_dir, workdir)

    assert result.ok is True and result.exit_code == 0
    assert result.error is None and result.skipped is None
    assert "recorded" in (workdir / LOG_FILE).read_text()


def test_the_script_is_pointed_at_the_run_directory(run_dir, workdir, script, src, record_path):
    VisualizeCli(script, src).run(run_dir, workdir)

    assert json.loads(record_path.read_text())["argv"] == ["--input", str(run_dir)]


def test_the_pipeline_src_leads_pythonpath_because_the_script_imports_it(
    run_dir, workdir, script, src, record_path, monkeypatch
):
    """Without this the real script dies at import, before parsing arguments."""
    monkeypatch.setenv("PYTHONPATH", "/already/here")

    VisualizeCli(script, src).run(run_dir, workdir)

    called = json.loads(record_path.read_text())
    assert called["pythonpath"].split(os.pathsep)[0] == str(src)
    assert "/already/here" in called["pythonpath"], "an existing PYTHONPATH was discarded"
    assert called["dontwritebytecode"] == "1"


def test_a_failing_script_reports_its_code_and_its_log_tail(
    run_dir, workdir, script, src, record_path, monkeypatch
):
    monkeypatch.setenv("EXIT_CODE", "1")

    result = VisualizeCli(script, src).run(run_dir, workdir)

    assert result.ok is False and result.exit_code == 1
    assert "recorded" in result.error and result.skipped is None


@pytest.mark.parametrize("emptied", ["images", "processed_annotations"])
def test_an_empty_run_is_skipped_rather_than_run_and_failed(
    run_dir, workdir, script, src, record_path, emptied
):
    """The script exits 1 on these. A run whose pages were all skipped is not broken."""
    for stale in (run_dir / emptied).iterdir():
        stale.unlink()

    result = VisualizeCli(script, src).run(run_dir, workdir)

    assert result.ok is False and result.exit_code is None
    assert emptied in result.skipped
    assert not record_path.exists(), "the script ran although there was nothing to draw"
    assert not (workdir / LOG_FILE).exists()


def test_a_run_directory_that_does_not_exist_is_skipped(
    tmp_path, workdir, script, src, record_path
):
    result = VisualizeCli(script, src).run(tmp_path / "nowhere", workdir)

    assert result.ok is False and "missing" in result.skipped
    assert not record_path.exists()


def test_an_annotation_directory_holding_no_json_is_skipped(
    run_dir, workdir, script, src, record_path
):
    """A stray non-JSON file must not read as 'there is work here'."""
    (run_dir / "processed_annotations" / "page000.json").unlink()
    (run_dir / "processed_annotations" / "notes.txt").write_text("hello")

    result = VisualizeCli(script, src).run(run_dir, workdir)

    assert result.ok is False and "processed_annotations" in result.skipped
    assert not record_path.exists()


def test_the_result_is_reportable_as_it_stands(run_dir, workdir, script, src, record_path):
    """The job record carries this dict straight to the API response."""
    result = VisualizeCli(script, src).run(run_dir, workdir)

    assert result.as_dict() == {"ok": True, "exit_code": 0, "skipped": None, "error": None}


def test_a_drawing_that_never_ends_is_killed_rather_than_held(run_dir, workdir, tmp_path):
    """It shares the single worker with every run that follows it."""
    script = tmp_path / "hang.py"
    script.write_text("import time; time.sleep(600)")

    with pytest.raises(ProcessTimeout):
        VisualizeCli(script, tmp_path / "src", timeout=1).run(run_dir, workdir)


def test_the_drawing_budget_leaves_room_for_the_largest_run_the_pipeline_allows():
    """Drawing is CPU work over files already on disk; the cap near 100 pages
    is the pipeline's RAM, not this."""
    assert DEFAULT_DRAW_TIMEOUT_SECONDS >= 10 * 60
