"""Reading a run in flight: its step headers, its pages, and their per-stage rows.

Every fixture is laid out in the pipeline's own formats -- the header
`_print_step` prints, the rows `_emit_metric` writes -- because the module
under test reads exactly those and nothing else.
"""

import json
from pathlib import Path

import pytest

from floorplan_service import progress
from floorplan_service.results import ArtifactOutsideRun
from floorplan_service.run_layout import (
    DEBUG_OVERLAYS_DIR,
    IMAGES_DIR,
    RAW_OVERLAY_SUFFIX,
    RUN_METRICS_FILE,
    SKIPPED_DIR,
)

PNG = b"\x89PNG\r\n\x1a\n"
RULE = "=" * 60


def header(title: str) -> str:
    """What `_print_step` prints."""
    return f"\n{RULE}\n{title}\n{RULE}\n"


def row(stem: str, stage: str, outcome: str = "ok", rooms: int = 3, reason: str = "") -> dict:
    """One `_emit_metric` row."""
    return {
        "page_id": stem,
        "stage": stage,
        "duration_ms": 1000,
        "outcome": outcome,
        "reject_reason": reason,
        "room_count_in": 0,
        "room_count_out": rooms,
    }


def write_rows(run_dir: Path, *rows: dict, tail: str = "") -> None:
    lines = "".join(json.dumps(record) + "\n" for record in rows)
    (run_dir / RUN_METRICS_FILE).write_text(lines + tail)


@pytest.fixture
def run(tmp_path):
    """An empty run directory and the path its console log would have."""
    run_dir = tmp_path / "run"
    for name in (IMAGES_DIR, SKIPPED_DIR, DEBUG_OVERLAYS_DIR):
        (run_dir / name).mkdir(parents=True)
    return run_dir, tmp_path / "release.log"


def page_images(run_dir: Path, directory: str, *stems: str) -> None:
    for stem in stems:
        (run_dir / directory / f"{stem}.png").write_bytes(PNG)


def test_a_run_that_has_written_nothing_reads_as_empty(tmp_path):
    state = progress.read(tmp_path / "never-created", tmp_path / "no.log")
    assert state.steps == [] and state.pages == [] and state.pages_total == 0
    assert state.vlm_done == 0 and state.drop_attribution is None


def test_steps_are_the_headers_printed_so_far_in_order(run):
    run_dir, log = run
    log.write_text(
        "INFO | pipeline | starting\n"
        + header("STEP 1: Resolving input to images")
        + "INFO | ocr | STEP 2 is mentioned mid-line and is not a header\n"
        + header("STEP 2: OCR text extraction + abbreviation recovery")
        + header("STEP 3.5: SAM label→room boundary expansion")
    )
    assert progress.read(run_dir, log).steps == [
        "STEP 1: Resolving input to images",
        "STEP 2: OCR text extraction + abbreviation recovery",
        "STEP 3.5: SAM label→room boundary expansion",
    ]


def test_every_page_image_counts_once_wherever_it_currently_is(run):
    run_dir, log = run
    page_images(run_dir, IMAGES_DIR, "doc_page000", "doc_page001")
    page_images(run_dir, SKIPPED_DIR, "doc_page002")
    state = progress.read(run_dir, log)
    assert [page.stem for page in state.pages] == ["doc_page000", "doc_page001", "doc_page002"]
    assert state.pages_total == 3


def test_a_page_moved_out_before_annotation_is_not_counted_as_work_to_do(run):
    """The classifier's pages never reach STEP 3; a STEP 4 zero-room page did."""
    run_dir, log = run
    page_images(run_dir, IMAGES_DIR, "plan")
    page_images(run_dir, SKIPPED_DIR, "notes", "empty")
    write_rows(
        run_dir,
        row("plan", progress.VLM_STAGE),
        row("empty", progress.VLM_STAGE, rooms=0),
        row("empty", progress.FILTER_STAGE, outcome="filtered", rooms=0, reason="no_rooms"),
    )
    state = progress.read(run_dir, log)
    by_stem = {page.stem: page for page in state.pages}
    assert by_stem["notes"].set_aside_before_annotation
    assert not by_stem["empty"].set_aside_before_annotation and by_stem["empty"].skipped
    assert state.pages_to_annotate == 2
    assert state.vlm_done == 2 and state.filter_done == 1
    assert by_stem["empty"].filter.reject_reason == "no_rooms"


def test_the_last_row_of_a_stage_is_what_the_page_ended_as(run):
    """A failed VLM call writes an `error` row; the OCR fallback that follows supersedes it."""
    run_dir, log = run
    page_images(run_dir, IMAGES_DIR, "p0")
    write_rows(
        run_dir,
        row("p0", progress.VLM_STAGE, outcome="error", rooms=0),
        row("p0", progress.VLM_STAGE, outcome="ok", rooms=7),
    )
    page, = progress.read(run_dir, log).pages
    assert page.vlm.outcome == "ok" and page.vlm.room_count_out == 7


def test_vlm_pages_are_listed_in_the_order_they_finished(run):
    run_dir, log = run
    page_images(run_dir, IMAGES_DIR, "a", "b", "c")
    write_rows(run_dir, row("c", progress.VLM_STAGE), row("a", progress.VLM_STAGE))
    assert progress.read(run_dir, log).vlm_done_order == ["c", "a"]


def test_a_half_written_last_row_is_skipped_until_it_is_whole(run):
    run_dir, log = run
    page_images(run_dir, IMAGES_DIR, "a", "b")
    write_rows(run_dir, row("a", progress.VLM_STAGE), tail='{"page_id": "b", "stage": "vlm_an')
    state = progress.read(run_dir, log)
    assert state.vlm_done == 1 and state.vlm_done_order == ["a"]


def test_rows_that_are_not_page_stage_records_are_ignored(run):
    run_dir, log = run
    page_images(run_dir, IMAGES_DIR, "a")
    write_rows(run_dir, row("a", "some_future_stage"), tail="[1, 2]\nnot json\n")
    page, = progress.read(run_dir, log).pages
    assert page.vlm is None and page.filter is None


def test_the_run_summary_row_carries_the_drops_per_filter(run):
    run_dir, log = run
    summary = {"page_id": "__run_summary__", "stage": progress.SUMMARY_STAGE,
               "drop_attribution": {"low_ink": 4, "geometric": 1}}
    write_rows(run_dir, summary)
    assert progress.read(run_dir, log).drop_attribution == {"low_ink": 4, "geometric": 1}


def test_a_page_reports_its_raw_overlay_once_step_3_has_drawn_it(run):
    run_dir, log = run
    page_images(run_dir, IMAGES_DIR, "drawn", "pending")
    (run_dir / DEBUG_OVERLAYS_DIR / f"drawn{RAW_OVERLAY_SUFFIX}").write_bytes(PNG)
    by_stem = {page.stem: page for page in progress.read(run_dir, log).pages}
    assert by_stem["drawn"].has_raw_overlay and not by_stem["pending"].has_raw_overlay


WHOLE_PNG = progress.PNG_SIGNATURE + b"pixels" + progress.PNG_END


def test_a_whole_png_is_read_as_written(tmp_path):
    path = tmp_path / "overlay.png"
    path.write_bytes(WHOLE_PNG)
    assert progress.finished_png(path) == WHOLE_PNG


@pytest.mark.parametrize("written", [
    progress.PNG_SIGNATURE + b"pixels",           # IEND not written yet
    WHOLE_PNG[:-1],                               # cut inside the IEND chunk
    b"",                                          # created, nothing written
    b"GIF89a" + progress.PNG_END,                 # not a PNG at all
])
def test_a_png_still_being_written_is_not_served(tmp_path, written):
    path = tmp_path / "overlay.png"
    path.write_bytes(written)
    assert progress.finished_png(path) is None


def test_a_missing_png_is_not_served(tmp_path):
    assert progress.finished_png(tmp_path / "absent.png") is None


def test_a_raw_overlay_stem_cannot_leave_the_overlay_directory(run):
    run_dir, _ = run
    with pytest.raises(ArtifactOutsideRun):
        progress.raw_overlay(run_dir, "../../release")
