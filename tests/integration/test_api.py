import json

import pytest
from fastapi.testclient import TestClient

from fakes import BATCH, WAIT_SECONDS, FakeRelease
from floorplan_service import results
from floorplan_service.api.app import create_app
from floorplan_service.releases import RUN_DIR, ReleaseResult

FAILED_PREFLIGHT = {"ok": False, "stage": "preflight", "checks": {"adapter": {"ok": False}}}
PASSED_POSTFLIGHT = {"ok": True, "stage": "postflight"}
PNG = b"\x89PNG\r\n\x1a\n"
STEM = "SHEET A1_page000"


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


# ---------------------------------------------------------------------------
# Upload. POST /jobs takes a name under the input root and refuses anything
# that leaves it, so bytes have to land in that root first.
# ---------------------------------------------------------------------------
def test_an_uploaded_plan_can_immediately_be_submitted_as_a_job(serve, settings):
    client, release, runner = serve(FakeRelease())

    upload = client.post("/uploads", files=[("files", ("plan.pdf", b"%PDF-1.7", "application/pdf"))])
    assert upload.status_code == 201
    name = upload.json()["input"]
    assert upload.json()["files"] == ["plan.pdf"]
    assert (settings.input_root / name / "plan.pdf").read_bytes() == b"%PDF-1.7"

    accepted = client.post("/jobs", json={"input": name})
    assert accepted.status_code == 202
    runner.wait(accepted.json()["id"], WAIT_SECONDS)
    (input_dir, _), = release.calls
    assert input_dir == (settings.input_root / name).resolve()


def test_a_type_the_pipeline_cannot_read_is_refused_and_stores_nothing(serve, settings):
    client, *_ = serve(FakeRelease())

    response = client.post("/uploads", files=[("files", ("payload.exe", b"MZ"))])

    assert response.status_code == 400
    assert list(settings.input_root.iterdir()) == [settings.input_root / BATCH]


def test_an_upload_carrying_no_file_is_rejected_by_the_schema(serve):
    client, *_ = serve(FakeRelease())
    assert client.post("/uploads", files=[]).status_code == 422


def test_an_upload_cannot_write_outside_the_input_root(serve, settings):
    client, *_ = serve(FakeRelease())

    response = client.post("/uploads", files=[("files", ("../../escaped.pdf", b"%PDF"))])

    assert response.status_code == 201 and response.json()["files"] == ["escaped.pdf"]
    assert not (settings.input_root.parent / "escaped.pdf").exists()


# ---------------------------------------------------------------------------
# Results. The run directory is written by the pipeline; FakeRelease writes
# nothing, so the test lays out what a finished run looks like.
# ---------------------------------------------------------------------------
@pytest.fixture
def finished(serve, settings):
    """A succeeded job whose run directory holds one drawn page."""
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(0, PASSED_POSTFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    run_dir = settings.runs_root / job_id / RUN_DIR
    annotations = run_dir / results.ANNOTATIONS_DIR
    overview = run_dir / results.VISUALIZATIONS_DIR / results.OVERVIEW_DIR
    regions = run_dir / results.VISUALIZATIONS_DIR / results.REGIONS_DIR
    for directory in (annotations, overview, regions):
        directory.mkdir(parents=True)
    (annotations / f"{STEM}.json").write_text(json.dumps({
        "image_file": f"{STEM}.png",
        "roomsRecognized": [{
            "id": 1,
            "type": "RESTROOM",
            "name": "STAFF WC",
            "confidence": 0.66,
            "coordinates": {"bbox": [1, 2, 3, 4], "box_convention": "label"},
        }],
    }))
    (overview / f"{STEM}{results.OVERVIEW_SUFFIX}").write_bytes(PNG)
    (regions / f"{STEM}_001_RESTROOM.png").write_bytes(PNG)
    return client, job_id


def test_a_finished_job_reports_how_its_run_was_drawn(serve):
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(0, PASSED_POSTFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    assert client.get(f"/jobs/{job_id}").json()["visualization"]["ok"] is True


def test_the_pages_of_a_run_carry_their_room_count_and_their_image_urls(finished):
    client, job_id = finished

    body = client.get(f"/jobs/{job_id}/pages").json()

    assert body["job_id"] == job_id and len(body["pages"]) == 1
    page, = body["pages"]
    assert page["stem"] == STEM and page["room_count"] == 1
    assert page["overview_url"] == f"/jobs/{job_id}/pages/{STEM}/overview.png"
    assert page["region_urls"] == [f"/jobs/{job_id}/pages/{STEM}/regions/{STEM}_001_RESTROOM.png"]


def test_every_url_a_page_advertises_resolves(finished):
    client, job_id = finished
    page, = client.get(f"/jobs/{job_id}/pages").json()["pages"]

    for url in [page["overview_url"], page["rooms_url"], *page["region_urls"]]:
        assert client.get(url).status_code == 200, url


def test_the_overview_is_served_as_an_image(finished):
    client, job_id = finished

    response = client.get(f"/jobs/{job_id}/pages/{STEM}/overview.png")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG


def test_the_room_list_states_the_box_convention_it_is_reporting(finished):
    client, job_id = finished

    body = client.get(f"/jobs/{job_id}/pages/{STEM}/rooms").json()

    assert body["box_convention"] == "label"
    room, = body["rooms"]
    assert room["type"] == "RESTROOM" and room["bbox"] == [1, 2, 3, 4]


def test_a_page_that_is_not_in_the_run_is_404(finished):
    client, job_id = finished
    assert client.get(f"/jobs/{job_id}/pages/page404/rooms").status_code == 404
    assert client.get(f"/jobs/{job_id}/pages/page404/overview.png").status_code == 404


def test_a_crop_belonging_to_another_page_is_404(finished):
    client, job_id = finished

    response = client.get(f"/jobs/{job_id}/pages/other/regions/{STEM}_001_RESTROOM.png")

    assert response.status_code == 404


def test_an_artifact_path_that_escapes_the_run_is_refused(finished):
    client, job_id = finished

    escaped = client.get(f"/jobs/{job_id}/pages/x/regions/x_%2E%2E%2F%2E%2E%2Fverdict.json")

    assert escaped.status_code in (400, 404)
    assert client.get(f"/jobs/{job_id}/pages/..%2F..%2Fverdict/rooms").status_code in (400, 404)


def test_results_of_an_unknown_job_are_404(serve):
    client, *_ = serve(FakeRelease())
    assert client.get("/jobs/nope/pages").status_code == 404
    assert client.get("/jobs/nope/pages/page000/rooms").status_code == 404
    assert client.get("/jobs/nope/pages/page000/overview.png").status_code == 404


def test_a_failed_drawing_can_be_redrawn_over_the_wire(serve, settings):
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(0, PASSED_POSTFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    response = client.post(f"/jobs/{job_id}/visualize")

    assert response.status_code == 200
    assert response.json()["visualization"]["ok"] is True
    assert response.json()["id"] == job_id


def test_redrawing_a_job_with_no_valid_release_is_409(serve):
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(1, FAILED_PREFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    assert client.post(f"/jobs/{job_id}/visualize").status_code == 409


def test_redrawing_an_unknown_job_is_404(serve):
    client, *_ = serve(FakeRelease())
    assert client.post("/jobs/does-not-exist/visualize").status_code == 404


def test_a_job_that_has_not_produced_a_run_lists_no_pages(serve):
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(1, FAILED_PREFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    body = client.get(f"/jobs/{job_id}/pages").json()

    assert body["pages"] == []
