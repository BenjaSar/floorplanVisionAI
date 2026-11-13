import threading

import pytest

from fakes import WAIT_SECONDS, FakeRelease
from floorplan_service.jobs import JobStatus
from floorplan_service.releases import ReleaseResult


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
