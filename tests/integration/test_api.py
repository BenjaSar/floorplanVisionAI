import io
import json
import threading
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from fakes import BATCH, WAIT_SECONDS, FakeRelease
from floorplan_service import progress, results
from floorplan_service.api.app import create_app
from floorplan_service.releases import LOG_FILE, RUN_DIR, ReleaseResult
from floorplan_service.run_layout import (
    ANNOTATIONS_DIR,
    COCO_DIR,
    COMBINE_DIR,
    COMBINE_OVERVIEW_DIR,
    COMBINE_OVERVIEW_SUFFIX,
    COMBINE_SUMMARY_FILE,
    DEBUG_OVERLAYS_DIR,
    DROPPED_DIR,
    IMAGES_DIR,
    RAW_OVERLAY_SUFFIX,
    RUN_METRICS_FILE,
    SKIPPED_DIR,
)

FAILED_PREFLIGHT = {"ok": False, "stage": "preflight", "checks": {"adapter": {"ok": False}}}
PASSED_POSTFLIGHT = {"ok": True, "stage": "postflight"}
PNG = b"\x89PNG\r\n\x1a\n"
STEM = "SHEET A1_page000"


@pytest.fixture
def serve(settings, make_runner):
    """Build a client over a FakeRelease; returns (client, release, runner).

    `runner_options` reach JobRunner and `app_options` reach create_app, so a
    test can inject the clocks the two of them read.
    """
    clients = []

    def build(release: FakeRelease, runner_options=None, app_options=None):
        runner = make_runner(release, **(runner_options or {}))
        client = TestClient(create_app(settings, release, runner, **(app_options or {})))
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


# ---------------------------------------------------------------------------
# Progress, skipped pages and the download. FakeRelease writes nothing, so the
# test lays out a run in the pipeline's own formats: one page for each way a
# page can end -- annotated, set aside by the classifier, emptied by STEP 4.
# ---------------------------------------------------------------------------
PLAN, NOTES, EMPTY = "doc_page000", "doc_page001", "doc_page006"
NOTES_REASON = "notes/schedule keyword: 'GENERAL NOTES'"
EMPTY_DROPS = {"ocr_name_unresolved": 14, "geometric": 1}
RUN_DROPS = {"ocr_name_unresolved": 14, "geometric": 3}
STEPS = ["STEP 1: Resolving input to images", "STEP 3: VLM room annotation"]
RULE = "=" * 60
START = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
# A raw overlay is served only once its last chunk is written.
WHOLE_PNG = progress.PNG_SIGNATURE + b"pixels" + progress.PNG_END


def ticking(*seconds: float):
    """A clock that returns START + each offset in turn, one per call."""
    readings = iter(START + timedelta(seconds=offset) for offset in seconds)
    return lambda: next(readings)


def fixed(seconds: float):
    return lambda: START + timedelta(seconds=seconds)


def metric(stem: str, stage: str, outcome: str, rooms: int, reason: str = "") -> dict:
    """One `_emit_metric` row."""
    return {"page_id": stem, "stage": stage, "duration_ms": 1000, "outcome": outcome,
            "reject_reason": reason, "room_count_in": 0, "room_count_out": rooms}


def lay_out_a_run(workdir):
    """Write what the pipeline would have written by the end of a three-page run."""
    run_dir = workdir / RUN_DIR
    for name in (IMAGES_DIR, SKIPPED_DIR, DEBUG_OVERLAYS_DIR, DROPPED_DIR, ANNOTATIONS_DIR,
                 COCO_DIR):
        (run_dir / name).mkdir(parents=True, exist_ok=True)
    (run_dir / IMAGES_DIR / f"{PLAN}.png").write_bytes(PNG)
    (run_dir / SKIPPED_DIR / f"{NOTES}.png").write_bytes(PNG)
    (run_dir / SKIPPED_DIR / f"{EMPTY}.png").write_bytes(PNG)
    (run_dir / DEBUG_OVERLAYS_DIR / f"{PLAN}{RAW_OVERLAY_SUFFIX}").write_bytes(WHOLE_PNG)
    rows = [
        metric(PLAN, progress.VLM_STAGE, "ok", 3),
        metric(EMPTY, progress.VLM_STAGE, "ok", 0),
        metric(PLAN, progress.FILTER_STAGE, "ok", 3),
        metric(EMPTY, progress.FILTER_STAGE, "filtered", 0, "no_rooms"),
        {"page_id": "__run_summary__", "stage": progress.SUMMARY_STAGE,
         "drop_attribution": RUN_DROPS},
    ]
    (run_dir / RUN_METRICS_FILE).write_text("".join(json.dumps(r) + "\n" for r in rows))
    (run_dir / DROPPED_DIR / f"{EMPTY}.json").write_text(json.dumps({
        "image_file": f"{EMPTY}.png",
        "drop_attribution": EMPTY_DROPS,
        "page_reason": "NO_ROOM_LABEL_CANDIDATES",
    }))
    (run_dir / "run_manifest_2026-12-09_100000.json").write_text(json.dumps({"image_status": {
        f"{NOTES}.png": {"classified_skip": True, "skip_reason": NOTES_REASON},
        f"{PLAN}.png": {"classified_skip": False, "skip_reason": None},
    }}))
    (run_dir / ANNOTATIONS_DIR / f"{PLAN}.json").write_text(json.dumps({"roomsRecognized": []}))
    (run_dir / COCO_DIR / "train.json").write_text(json.dumps({"images": []}))
    (workdir / LOG_FILE).write_text(
        "INFO | starting\n" + "".join(f"\n{RULE}\n{step}\n{RULE}\n" for step in STEPS)
    )


@pytest.fixture
def laid_out(serve, settings):
    """A succeeded job whose run directory holds the three-page run."""
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(0, PASSED_POSTFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)
    lay_out_a_run(settings.runs_root / job_id)
    return client, job_id


@pytest.fixture
def held_open(serve):
    """A job whose run has started and does not end until the test lets it."""
    gate = threading.Event()
    release = FakeRelease(gate=gate)
    client, _, runner = serve(release)
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    assert release.started.wait(WAIT_SECONDS)
    yield client, job_id
    gate.set()
    runner.wait(job_id, WAIT_SECONDS)


def test_a_finished_job_reports_the_time_it_took_by_the_service_clock(serve):
    client, _, runner = serve(
        FakeRelease(run_result=ReleaseResult(0, PASSED_POSTFLIGHT)),
        runner_options={"clock": ticking(0, 95)},
        app_options={"clock": fixed(9 * 3600)},
    )
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    body = client.get(f"/jobs/{job_id}").json()

    assert body["elapsed_seconds"] == 95
    assert datetime.fromisoformat(body["started_at"]) == START
    assert datetime.fromisoformat(body["finished_at"]) == START + timedelta(seconds=95)


def test_a_running_job_is_timed_against_the_service_clock(serve):
    gate = threading.Event()
    release = FakeRelease(gate=gate)
    client, _, runner = serve(
        release, runner_options={"clock": ticking(0, 1)}, app_options={"clock": fixed(40)}
    )
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    assert release.started.wait(WAIT_SECONDS)

    body = client.get(f"/jobs/{job_id}").json()

    assert body["status"] == "running" and body["finished_at"] is None
    assert body["elapsed_seconds"] == 40
    gate.set()
    runner.wait(job_id, WAIT_SECONDS)


def test_a_job_that_has_written_nothing_reports_empty_progress(serve):
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(1, FAILED_PREFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    body = client.get(f"/jobs/{job_id}/progress").json()

    assert body["status"] == "failed" and body["steps"] == [] and body["pages"] == []
    assert body["pages_total"] == body["vlm_done"] == body["filter_done"] == 0
    assert body["drop_attribution"] is None


def test_a_running_job_reports_the_steps_and_pages_its_run_has_written(held_open, settings):
    client, job_id = held_open
    lay_out_a_run(settings.runs_root / job_id)

    body = client.get(f"/jobs/{job_id}/progress").json()

    assert body["status"] == "running" and body["steps"] == STEPS
    assert body["pages_total"] == 3 and body["pages_to_annotate"] == 2
    assert body["vlm_done"] == 2 and body["filter_done"] == 2
    assert body["vlm_done_order"] == [PLAN, EMPTY]
    assert body["drop_attribution"] == RUN_DROPS
    by_stem = {page["stem"]: page for page in body["pages"]}
    assert by_stem[NOTES]["set_aside_before_annotation"] is True
    assert by_stem[EMPTY]["skipped"] is True and by_stem[EMPTY]["filter"]["reject_reason"] == "no_rooms"
    assert by_stem[PLAN]["raw_overlay_url"] == f"/jobs/{job_id}/pages/{PLAN}/raw_overlay.png"
    assert by_stem[EMPTY]["raw_overlay_url"] is None


def test_every_raw_overlay_progress_advertises_is_served_as_an_image(laid_out):
    client, job_id = laid_out
    pages = client.get(f"/jobs/{job_id}/progress").json()["pages"]
    urls = [page["raw_overlay_url"] for page in pages if page["raw_overlay_url"]]

    assert urls
    for url in urls:
        response = client.get(url)
        assert response.status_code == 200, url
        assert response.headers["content-type"] == "image/png"
        assert response.content == WHOLE_PNG


def test_a_raw_overlay_not_drawn_yet_is_404(laid_out):
    client, job_id = laid_out
    assert client.get(f"/jobs/{job_id}/pages/{EMPTY}/raw_overlay.png").status_code == 404


def test_a_raw_overlay_still_being_written_is_404_until_it_is_whole(laid_out, settings):
    """Measured 2026-12-09: streaming an overlay STEP 3 was still writing broke the response."""
    client, job_id = laid_out
    overlay = settings.runs_root / job_id / RUN_DIR / DEBUG_OVERLAYS_DIR / f"{EMPTY}{RAW_OVERLAY_SUFFIX}"
    url = f"/jobs/{job_id}/pages/{EMPTY}/raw_overlay.png"

    overlay.write_bytes(WHOLE_PNG[:-12])
    assert client.get(url).status_code == 404

    overlay.write_bytes(WHOLE_PNG)
    assert client.get(url).content == WHOLE_PNG


def test_each_skipped_page_carries_the_reason_the_run_recorded(laid_out):
    client, job_id = laid_out

    body = client.get(f"/jobs/{job_id}/skipped").json()

    assert body["job_id"] == job_id
    by_stem = {page["stem"]: page for page in body["pages"]}
    assert sorted(by_stem) == [NOTES, EMPTY]
    assert by_stem[NOTES]["classified_skip"] is True
    assert by_stem[NOTES]["skip_reason"] == NOTES_REASON
    assert by_stem[EMPTY]["classified_skip"] is False
    assert by_stem[EMPTY]["page_reason"] == "NO_ROOM_LABEL_CANDIDATES"
    assert by_stem[EMPTY]["drop_attribution"] == EMPTY_DROPS


def test_every_skipped_image_url_resolves(laid_out):
    client, job_id = laid_out
    pages = client.get(f"/jobs/{job_id}/skipped").json()["pages"]

    for page in pages:
        response = client.get(page["image_url"])
        assert response.status_code == 200, page["image_url"]
        assert response.headers["content-type"] == "image/png" and response.content == PNG


def test_a_skipped_image_that_is_not_in_the_run_is_404(laid_out):
    client, job_id = laid_out
    assert client.get(f"/jobs/{job_id}/skipped/{PLAN}.png").status_code == 404


def test_a_progress_or_skipped_path_that_escapes_the_run_is_refused(laid_out):
    client, job_id = laid_out
    escapes = [
        f"/jobs/{job_id}/skipped/..%2F..%2F{LOG_FILE}",
        f"/jobs/{job_id}/pages/..%2F..%2Frelease/raw_overlay.png",
    ]
    for url in escapes:
        assert client.get(url).status_code in (400, 404), url


def test_the_download_holds_the_annotations_and_coco_files_as_written(laid_out, settings):
    client, job_id = laid_out

    response = client.get(f"/jobs/{job_id}/export.zip")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert f'filename="{job_id}.zip"' in response.headers["content-disposition"]
    run_dir = settings.runs_root / job_id / RUN_DIR
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        names = sorted(bundle.namelist())
        assert names == sorted([f"{ANNOTATIONS_DIR}/{PLAN}.json", f"{COCO_DIR}/train.json"])
        for name in names:
            assert bundle.read(name) == (run_dir / name).read_bytes()


def test_a_job_that_failed_its_release_has_nothing_to_download(serve):
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(1, FAILED_PREFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    assert client.get(f"/jobs/{job_id}/export.zip").status_code == 409


def test_a_running_job_cannot_be_downloaded_yet(held_open):
    client, job_id = held_open
    assert client.get(f"/jobs/{job_id}/export.zip").status_code == 409


def test_a_valid_release_that_wrote_no_annotations_is_404_to_download(serve):
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(0, PASSED_POSTFLIGHT)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    assert client.get(f"/jobs/{job_id}/export.zip").status_code == 404


def test_progress_skipped_and_download_of_an_unknown_job_are_404(serve):
    client, *_ = serve(FakeRelease())
    for url in ("/jobs/nope/progress", "/jobs/nope/skipped", "/jobs/nope/skipped/p.png",
                "/jobs/nope/pages/p/raw_overlay.png", "/jobs/nope/export.zip"):
        assert client.get(url).status_code == 404, url


# --- room combine ----------------------------------------------------------------

COMBINED_PAGE = {
    "image_file": f"{STEM}.png",
    "zones_source": "processed_annotations",
    "exclusion_zones": [],
    "rooms": [{"id": 1, "name": "STAFF WC", "type": "RESTROOM", "label_bbox": [1, 2, 3, 4],
               "extent": {"bbox": [0, 0, 10, 10], "score": 0.91, "source": "xmarva"}}],
    "unnamed_rooms": [{"bbox": [20, 20, 30, 30], "score": 0.7, "source": "xmarva", "labels_inside": 0}],
    "counts": {"xmarva_boxes": 3, "zone_dropped": 1, "kept": 2, "rooms": 1, "rooms_with_extent": 1,
               "unnamed_rooms": 1, "unnamed_with_labels_inside": 0},
}


@pytest.fixture
def combined(finished, settings):
    """The finished job, after release.py's room-combine step wrote its result."""
    client, job_id = finished
    out = settings.runs_root / job_id / RUN_DIR / COMBINE_DIR
    (out / COMBINE_OVERVIEW_DIR).mkdir(parents=True)
    (out / f"{STEM}.json").write_text(json.dumps(COMBINED_PAGE))
    (out / COMBINE_SUMMARY_FILE).write_text(json.dumps({"pages": 1}))
    (out / COMBINE_OVERVIEW_DIR / f"{STEM}{COMBINE_OVERVIEW_SUFFIX}").write_bytes(PNG)
    return client, job_id


def test_a_combined_page_advertises_its_rooms_and_picture(combined):
    client, job_id = combined

    page, = client.get(f"/jobs/{job_id}/pages").json()["pages"]

    assert page["room_count"] == 1 and page["combined_room_count"] == 2
    assert page["combined_url"] == f"/jobs/{job_id}/pages/{STEM}/combined"
    assert page["combined_overview_url"] == f"/jobs/{job_id}/pages/{STEM}/combined.png"
    for url in (page["combined_url"], page["combined_overview_url"]):
        assert client.get(url).status_code == 200, url


def test_combined_rooms_carry_the_label_box_the_extent_and_the_unnamed_rooms(combined):
    client, job_id = combined

    body = client.get(f"/jobs/{job_id}/pages/{STEM}/combined").json()

    assert body["extent_source"] == "xmarva"
    room, = body["rooms"]
    assert room["name"] == "STAFF WC" and room["label_bbox"] == [1, 2, 3, 4]
    assert room["extent_bbox"] == [0, 0, 10, 10] and room["extent_score"] == 0.91
    assert body["unnamed_rooms"] == [{"bbox": [20, 20, 30, 30], "score": 0.7, "labels_inside": 0}]
    assert body["counts"]["zone_dropped"] == 1


def test_the_combined_picture_is_served_as_an_image(combined):
    client, job_id = combined

    response = client.get(f"/jobs/{job_id}/pages/{STEM}/combined.png")

    assert response.headers["content-type"] == "image/png" and response.content == PNG


def test_a_run_that_was_not_combined_keeps_todays_page_and_404s_the_combined_routes(finished):
    client, job_id = finished

    page, = client.get(f"/jobs/{job_id}/pages").json()["pages"]

    assert page["combined_room_count"] is None
    assert page["combined_url"] is None and page["combined_overview_url"] is None
    assert client.get(f"/jobs/{job_id}/pages/{STEM}/combined").status_code == 404
    assert client.get(f"/jobs/{job_id}/pages/{STEM}/combined.png").status_code == 404
    # The label routes are unchanged.
    assert client.get(page["rooms_url"]).json()["box_convention"] == "label"


def test_the_combine_summary_is_not_a_page(combined):
    client, job_id = combined
    assert client.get(f"/jobs/{job_id}/pages/summary/combined").status_code == 404


def test_a_combined_path_that_escapes_the_run_is_refused(combined):
    client, job_id = combined
    assert client.get(f"/jobs/{job_id}/pages/..%2F..%2Fx/combined").status_code in (400, 404)


def test_the_room_combine_block_reaches_the_client_in_the_verdict(serve):
    verdict = {**PASSED_POSTFLIGHT, "room_combine": {"status": "ok", "pages": 1, "totals": {"rooms": 1}}}
    client, _, runner = serve(FakeRelease(run_result=ReleaseResult(0, verdict)))
    job_id = client.post("/jobs", json={"input": BATCH}).json()["id"]
    runner.wait(job_id, WAIT_SECONDS)

    assert client.get(f"/jobs/{job_id}").json()["verdict"]["room_combine"]["status"] == "ok"
