"""Pages that left no processed annotation, and why, read from the run's own records.

The two writers are the run manifest's `image_status` and the
`dropped_page_attribution/` records; the fixtures carry their real field names
(`dropped_page_record` / `failed_page_record` in the pipeline's sft_validator).
"""

import json
from pathlib import Path

import pytest

from floorplan_service import results
from floorplan_service.results import ArtifactOutsideRun
from floorplan_service.run_layout import DROPPED_DIR, SKIPPED_DIR

PNG = b"\x89PNG\r\n\x1a\n"


def manifest(run_dir: Path, name: str, statuses: dict) -> None:
    (run_dir / name).write_text(json.dumps({"argv": [], "image_status": statuses}))


def status(classified_skip=False, skip_reason=None) -> dict:
    return {"loaded": True, "ocr": True, "annotated": not classified_skip,
            "classified_skip": classified_skip, "skip_reason": skip_reason}


@pytest.fixture
def run_dir(tmp_path) -> Path:
    run = tmp_path / "run"
    (run / SKIPPED_DIR).mkdir(parents=True)
    (run / DROPPED_DIR).mkdir(parents=True)
    return run


def test_a_classifier_skip_carries_the_reason_from_the_manifest(run_dir):
    (run_dir / SKIPPED_DIR / "doc_page001.png").write_bytes(PNG)
    manifest(run_dir, "run_manifest_2026-12-09_100000.json", {
        "doc_page001.png": status(True, "notes/schedule keyword: 'GENERAL NOTES'"),
    })
    page, = results.skipped(run_dir)
    assert page.classified_skip and page.skip_reason == "notes/schedule keyword: 'GENERAL NOTES'"
    assert page.has_image and page.image_file == "doc_page001.png"
    assert page.page_reason is None and page.drop_attribution == {}


def test_a_zero_room_page_carries_its_drops_per_filter(run_dir):
    (run_dir / SKIPPED_DIR / "doc_page006.png").write_bytes(PNG)
    (run_dir / DROPPED_DIR / "doc_page006.json").write_text(json.dumps({
        "image_file": "doc_page006.png",
        "drop_attribution": {"ocr_name_unresolved": 14, "geometric": 1},
        "drop_detail": {"geometric": [{"room_name": "", "bbox": [1, 2, 3, 4]}]},
        "page_reason": "NO_ROOM_LABEL_CANDIDATES",
    }))
    manifest(run_dir, "run_manifest_2026-12-09_100000.json", {"doc_page006.png": status()})
    page, = results.skipped(run_dir)
    assert not page.classified_skip
    assert page.page_reason == "NO_ROOM_LABEL_CANDIDATES"
    assert page.drop_attribution == {"ocr_name_unresolved": 14, "geometric": 1}


def test_a_page_whose_post_processing_failed_is_listed_without_an_image(run_dir):
    """STEP 4 records the failure but leaves the image where it was, not in skipped_pages/."""
    (run_dir / DROPPED_DIR / "doc_page003.json").write_text(json.dumps({
        "image_file": "doc_page003.png",
        "page_reason": "POST_PROCESSING_FAILED",
        "error": "AttributeError: 'NoneType' object has no attribute 'strip'",
    }))
    page, = results.skipped(run_dir)
    assert not page.has_image and page.image_file == "doc_page003.png"
    assert page.error.startswith("AttributeError")


def test_before_the_manifest_exists_a_skip_is_listed_without_a_reason(run_dir):
    """The manifest is written when the run ends; nothing is guessed before then."""
    (run_dir / SKIPPED_DIR / "doc_page001.png").write_bytes(PNG)
    page, = results.skipped(run_dir)
    assert page.has_image and not page.classified_skip and page.skip_reason is None


def test_the_newest_manifest_is_the_one_read(run_dir):
    (run_dir / SKIPPED_DIR / "p.png").write_bytes(PNG)
    manifest(run_dir, "run_manifest_2026-12-09_090000.json", {"p.png": status(True, "old")})
    manifest(run_dir, "run_manifest_2026-12-09_100000.json", {"p.png": status(True, "new")})
    page, = results.skipped(run_dir)
    assert page.skip_reason == "new"


def test_pages_are_listed_once_each_in_stem_order(run_dir):
    for stem in ("b", "a"):
        (run_dir / SKIPPED_DIR / f"{stem}.png").write_bytes(PNG)
    (run_dir / DROPPED_DIR / "a.json").write_text(json.dumps({"image_file": "a.png"}))
    assert [page.stem for page in results.skipped(run_dir)] == ["a", "b"]


def test_a_run_with_no_skipped_pages_lists_nothing(tmp_path):
    assert results.skipped(tmp_path / "run") == []


def test_a_skipped_image_name_cannot_leave_the_directory(run_dir):
    with pytest.raises(ArtifactOutsideRun):
        results.skipped_image(run_dir, "../release.log")
