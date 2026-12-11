import threading
from datetime import datetime, timedelta, timezone

import pytest

from fakes import WAIT_SECONDS, FakeRelease, FakeVisualizer
from floorplan_service.jobs import JobStatus, NoRunToDraw
from floorplan_service.process import ProcessTimeout
from floorplan_service.releases import RUN_DIR, ReleaseResult
from floorplan_service.visualize import VisualizationResult

PASSED = ReleaseResult(0, {"ok": True, "stage": "postflight"})


def test_a_passing_run_succeeds_and_carries_its_verdict(make_runner, settings):
    verdict = {"ok": True, "stage": "postflight"}
    runner = make_runner(FakeRelease(run_result=ReleaseResult(0, verdict)))
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)
    assert job.status is JobStatus.SUCCEEDED
    assert job.exit_code == 0 and job.verdict == verdict and job.error is None


def test_each_job_gets_its_own_directory_under_the_runs_root(make_runner, settings):
    release = FakeRelease()
    runner = make_runner(release)
    first, second = runner.submit(settings.input_root), runner.submit(settings.input_root)
    runner.wait(first.id, WAIT_SECONDS), runner.wait(second.id, WAIT_SECONDS)
    assert first.workdir != second.workdir
    assert first.workdir == settings.runs_root / first.id and first.workdir.is_dir()


def test_a_failed_release_check_fails_the_job_and_keeps_the_verdict(make_runner, settings):
    verdict = {"ok": False, "stage": "preflight"}
    runner = make_runner(FakeRelease(run_result=ReleaseResult(1, verdict)))
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)
    assert job.status is JobStatus.FAILED
    assert job.exit_code == 1 and job.verdict == verdict and job.error is None


def test_a_pipeline_that_died_fails_the_job_with_the_log_tail(make_runner, settings):
    runner = make_runner(FakeRelease(run_result=ReleaseResult(137, None, "killed: out of memory")))
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)
    assert job.status is JobStatus.FAILED and job.exit_code == 137
    assert job.verdict is None and job.error == "killed: out of memory"


def test_a_run_that_cannot_start_ends_failed_with_the_reason(make_runner, settings):
    runner = make_runner(FakeRelease(raises=FileNotFoundError("no interpreter")))
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)
    assert job.status is JobStatus.FAILED and job.exit_code is None
    assert "FileNotFoundError" in job.error and "no interpreter" in job.error


def test_runs_are_serialized_so_a_second_job_waits_its_turn(make_runner, settings):
    gate = threading.Event()
    release = FakeRelease(gate=gate)
    runner = make_runner(release)

    first = runner.submit(settings.input_root)
    assert release.started.wait(WAIT_SECONDS), "first run never began"
    second = runner.submit(settings.input_root)

    assert runner.get(first.id).status is JobStatus.RUNNING
    assert runner.get(second.id).status is JobStatus.QUEUED
    assert len(release.calls) == 1, "second run started while the first held the GPU"

    gate.set()
    assert runner.wait(first.id, WAIT_SECONDS).status is JobStatus.SUCCEEDED
    assert runner.wait(second.id, WAIT_SECONDS).status is JobStatus.SUCCEEDED
    assert len(release.calls) == 2
    assert not release.gate_timed_out, "a run waited out its gate; the order above proves nothing"


def test_get_returns_a_snapshot_not_the_live_job(make_runner, settings):
    gate = threading.Event()
    runner = make_runner(FakeRelease(gate=gate))
    submitted = runner.submit(settings.input_root)
    snapshot = runner.get(submitted.id)
    gate.set()
    runner.wait(submitted.id, WAIT_SECONDS)
    assert snapshot.status is not JobStatus.SUCCEEDED


def test_an_unknown_job_is_none_and_waiting_on_it_is_an_error(make_runner):
    runner = make_runner(FakeRelease())
    assert runner.get("nope") is None
    with pytest.raises(KeyError):
        runner.wait("nope")


# ---------------------------------------------------------------------------
# Drawing the run. Nothing used to call the visualizer, so every run finished
# with annotations nobody could look at.
# ---------------------------------------------------------------------------
def test_a_valid_release_is_drawn_without_anyone_asking(make_runner, settings):
    visualizer = FakeVisualizer()
    runner = make_runner(FakeRelease(run_result=PASSED), visualize=visualizer)

    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert job.status is JobStatus.SUCCEEDED
    assert job.visualization == {"ok": True, "exit_code": 0, "skipped": None, "error": None}
    (run_dir, workdir), = visualizer.calls
    assert run_dir == job.workdir / RUN_DIR and workdir == job.workdir


def test_a_failed_run_is_not_drawn(make_runner, settings):
    visualizer = FakeVisualizer()
    runner = make_runner(
        FakeRelease(run_result=ReleaseResult(1, {"ok": False, "stage": "preflight"})),
        visualize=visualizer,
    )

    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert job.status is JobStatus.FAILED and job.visualization is None
    assert visualizer.calls == [], "a run that never happened was drawn"


def test_a_run_whose_verdict_failed_is_not_drawn(make_runner, settings):
    """Pictures of a run that failed its postflight are pictures of nothing."""
    visualizer = FakeVisualizer()
    runner = make_runner(
        FakeRelease(run_result=ReleaseResult(0, {"ok": False, "stage": "postflight"})),
        visualize=visualizer,
    )

    runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert visualizer.calls == []


def test_a_crashed_pipeline_with_no_verdict_is_not_drawn(make_runner, settings):
    visualizer = FakeVisualizer()
    runner = make_runner(
        FakeRelease(run_result=ReleaseResult(137, None, "killed")), visualize=visualizer
    )

    runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert visualizer.calls == []


def test_a_visualizer_that_fails_leaves_the_job_successful(make_runner, settings):
    """The detections are the product; the pictures are a view of them."""
    visualizer = FakeVisualizer(VisualizationResult(ok=False, exit_code=1, error="no PIL"))
    runner = make_runner(FakeRelease(run_result=PASSED), visualize=visualizer)

    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert job.status is JobStatus.SUCCEEDED and job.error is None
    assert job.visualization["ok"] is False and job.visualization["error"] == "no PIL"


def test_a_visualizer_that_raises_leaves_the_job_successful_and_says_why(make_runner, settings):
    visualizer = FakeVisualizer(raises=FileNotFoundError("no such script"))
    runner = make_runner(FakeRelease(run_result=PASSED), visualize=visualizer)

    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert job.status is JobStatus.SUCCEEDED
    assert job.visualization["ok"] is False
    assert "FileNotFoundError" in job.visualization["error"]


def test_a_skipped_drawing_is_reported_as_skipped_not_as_a_failure(make_runner, settings):
    visualizer = FakeVisualizer(VisualizationResult(ok=False, skipped="images/ is empty"))
    runner = make_runner(FakeRelease(run_result=PASSED), visualize=visualizer)

    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert job.status is JobStatus.SUCCEEDED
    assert job.visualization["skipped"] == "images/ is empty"
    assert job.visualization["error"] is None


# ---------------------------------------------------------------------------
# Budgets. A subprocess with no end holds the single worker for as long as the
# service stays up.
# ---------------------------------------------------------------------------
def test_a_run_that_timed_out_fails_the_job_and_says_so(make_runner, settings):
    expired = ProcessTimeout("the release", 43200)
    runner = make_runner(FakeRelease(raises=expired))

    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert job.status is JobStatus.FAILED and job.exit_code is None
    assert "the release" in job.error and "43200s" in job.error


def test_a_drawing_that_timed_out_leaves_the_job_successful(make_runner, settings):
    visualizer = FakeVisualizer(raises=ProcessTimeout("the visualizer", 1800))
    runner = make_runner(FakeRelease(run_result=PASSED), visualize=visualizer)

    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    assert job.status is JobStatus.SUCCEEDED and job.error is None
    assert "the visualizer" in job.visualization["error"]


# ---------------------------------------------------------------------------
# Re-drawing. The detections are on disk; a failed drawing used to cost the
# whole run to recover.
# ---------------------------------------------------------------------------
def test_a_failed_drawing_can_be_redrawn_without_running_the_pipeline_again(
    make_runner, settings
):
    visualizer = FakeVisualizer(VisualizationResult(ok=False, exit_code=1, error="no PIL"))
    release = FakeRelease(run_result=PASSED)
    runner = make_runner(release, visualize=visualizer)
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)
    assert job.visualization["ok"] is False

    visualizer.result = VisualizationResult(ok=True, exit_code=0)
    redrawn = runner.visualize(job.id)

    assert redrawn.visualization["ok"] is True
    assert len(visualizer.calls) == 2, "the second drawing never happened"
    assert len(release.calls) == 1, "the pipeline ran again to redraw a run it had already made"


def test_a_redraw_is_pointed_at_the_same_run_as_the_first_drawing(make_runner, settings):
    visualizer = FakeVisualizer()
    runner = make_runner(FakeRelease(run_result=PASSED), visualize=visualizer)
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    runner.visualize(job.id)

    first, second = visualizer.calls
    assert first == second == (job.workdir / RUN_DIR, job.workdir)


def test_a_job_with_no_valid_release_cannot_be_redrawn(make_runner, settings):
    """Pictures of a run that failed its postflight are pictures of nothing."""
    visualizer = FakeVisualizer()
    runner = make_runner(
        FakeRelease(run_result=ReleaseResult(0, {"ok": False, "stage": "postflight"})),
        visualize=visualizer,
    )
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)

    with pytest.raises(NoRunToDraw):
        runner.visualize(job.id)

    assert visualizer.calls == []


def test_redrawing_an_unknown_job_is_an_error(make_runner):
    runner = make_runner(FakeRelease())
    with pytest.raises(KeyError):
        runner.visualize("nope")


# ---------------------------------------------------------------------------
# Timing. The clock is injected, so the timestamps are exact, not "close to now".
# ---------------------------------------------------------------------------
START = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def ticking(*seconds: float):
    """A clock that returns START + each offset in turn, one per call."""
    readings = iter(START + timedelta(seconds=offset) for offset in seconds)
    return lambda: next(readings)


def test_a_finished_job_records_when_it_started_and_when_it_ended(make_runner, settings):
    runner = make_runner(FakeRelease(run_result=PASSED), clock=ticking(0, 95))
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)
    assert job.started_at == START and job.finished_at == START + timedelta(seconds=95)
    assert job.elapsed_seconds(now=START + timedelta(hours=9)) == 95


def test_a_running_job_is_timed_against_now(make_runner, settings):
    gate = threading.Event()
    release = FakeRelease(gate=gate)
    runner = make_runner(release, clock=ticking(0, 1))
    job_id = runner.submit(settings.input_root).id
    assert release.started.wait(WAIT_SECONDS)

    running = runner.get(job_id)
    assert running.finished_at is None
    assert running.elapsed_seconds(now=START + timedelta(seconds=40)) == 40
    gate.set()
    runner.wait(job_id, WAIT_SECONDS)


def test_a_queued_job_has_not_started_and_has_no_elapsed_time(make_runner, settings):
    gate = threading.Event()
    release = FakeRelease(gate=gate)
    runner = make_runner(release, clock=ticking(0, 1, 2, 3))
    first = runner.submit(settings.input_root)
    assert release.started.wait(WAIT_SECONDS)
    queued = runner.submit(settings.input_root)

    waiting = runner.get(queued.id)
    assert waiting.started_at is None and waiting.elapsed_seconds(now=START) is None
    gate.set()
    runner.wait(first.id, WAIT_SECONDS), runner.wait(queued.id, WAIT_SECONDS)


def test_a_run_that_cannot_start_still_records_when_it_ended(make_runner, settings):
    runner = make_runner(FakeRelease(raises=OSError("no interpreter")), clock=ticking(0, 3))
    job = runner.wait(runner.submit(settings.input_root).id, WAIT_SECONDS)
    assert job.status is JobStatus.FAILED and job.finished_at == START + timedelta(seconds=3)
