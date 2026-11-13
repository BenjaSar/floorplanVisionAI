import pytest
from fastapi.testclient import TestClient

from fakes import BATCH, WAIT_SECONDS, FakeRelease
from floorplan_service.api.app import create_app
from floorplan_service.releases import ReleaseResult

FAILED_PREFLIGHT = {"ok": False, "stage": "preflight", "checks": {"adapter": {"ok": False}}}


@pytest.fixture
def serve(settings, make_runner):
    """Build a client over a FakeRelease; returns (client, release, runner)."""
    clients = []

    def build(release: FakeRelease):
        runner = make_runner(release)
        client = TestClient(create_app(settings, release, runner))
        client.__enter__()
        clients.append(client)
        return client, release, runner

    yield build
    for client in clients:
        client.__exit__(None, None, None)


def test_health_is_a_cheap_liveness_probe(serve):
    client, *_ = serve(FakeRelease())
    assert client.get("/health").json() == {"status": "ok"}


def test_release_is_200_with_the_verdict_when_the_release_is_intact(serve):
    verdict = {"ok": True, "stage": "preflight"}
    client, *_ = serve(FakeRelease(check_result=ReleaseResult(0, verdict)))
    response = client.get("/release")
    assert response.status_code == 200 and response.json() == verdict


def test_release_is_503_and_names_the_failing_check_when_it_is_not(serve):
    client, *_ = serve(FakeRelease(check_result=ReleaseResult(1, FAILED_PREFLIGHT)))
    response = client.get("/release")
    assert response.status_code == 503
    assert response.json()["checks"]["adapter"]["ok"] is False


def test_release_explains_a_crash_that_left_no_verdict(serve):
    client, *_ = serve(FakeRelease(check_result=ReleaseResult(2, None, "ImportError: no module")))
    response = client.get("/release")
    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False and "ImportError" in body["log_tail"]


def test_a_job_is_accepted_runs_and_reports_the_release_verdict(serve):
    verdict = {"ok": True, "stage": "postflight"}
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(0, verdict)))
    accepted = client.post("/jobs", json={"input": BATCH})
    assert accepted.status_code == 202
    job_id = accepted.json()["id"]
    runner.wait(job_id, WAIT_SECONDS)
    finished = client.get(f"/jobs/{job_id}").json()
    assert finished["status"] == "succeeded" and finished["verdict"] == verdict


def test_a_job_that_fails_preflight_surfaces_why(serve):
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(1, FAILED_PREFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)
    finished = client.get(f"/jobs/{job_id}").json()
    assert finished["status"] == "failed" and finished["exit_code"] == 1
    assert finished["verdict"]["checks"]["adapter"]["ok"] is False


def test_an_input_that_escapes_the_root_is_refused_and_starts_nothing(serve, settings):
    client, release, _ = serve(FakeRelease())
    response = client.post("/jobs", json={"input": "../.."})
    assert response.status_code == 400
    assert release.calls == [] and list(settings.runs_root.iterdir()) == []


def test_a_missing_input_is_404_and_starts_nothing(serve, settings):
    client, release, _ = serve(FakeRelease())
    assert client.post("/jobs", json={"input": "no-such-dir"}).status_code == 404
    assert release.calls == [] and list(settings.runs_root.iterdir()) == []


def test_an_empty_input_name_is_rejected_by_the_schema(serve):
    client, *_ = serve(FakeRelease())
    assert client.post("/jobs", json={"input": ""}).status_code == 422


def test_a_caller_cannot_choose_where_the_run_is_written(serve, settings):
    client, release, runner = serve(FakeRelease())
    job_id = client.post(
        "/jobs", json={"input": BATCH, "output": "/etc", "workdir": "/etc"}
    ).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)
    (_, workdir), = release.calls
    assert workdir == settings.runs_root / job_id


def test_an_unknown_job_is_404(serve):
    client, *_ = serve(FakeRelease())
    assert client.get("/jobs/does-not-exist").status_code == 404
