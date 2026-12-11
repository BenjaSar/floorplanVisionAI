"""Reading a finished run: pages, rooms, and the paths of its pictures."""

import json
from pathlib import Path

import pytest

from floorplan_service import results
from floorplan_service.results import ArtifactOutsideRun

PNG = b"\x89PNG\r\n\x1a\n"


def annotation(stem: str, rooms: int, legacy: int = 0) -> dict:
    """A page carrying the same rooms twice, in the two box conventions.

    `legacy` is deliberately allowed to differ from `rooms`: the two lists are
    what the pipeline writes, and a reader that picks the wrong one has to be
    visible in a test, not in a UI.
    """
    return {
        "image_file": f"{stem}.png",
        "roomsRecognized": [
            {
                "id": index,
                "type": "RESTROOM",
                "name": f"room {index}",
                "confidence": 0.66,
                "coordinates": {"bbox": [1, 2, 3, 4], "box_convention": "label"},
            }
            for index in range(rooms)
        ],
        "rooms": [{"category": "RESTROOM", "bbox": [1, 2, 2, 2]} for _ in range(legacy)],
    }


@pytest.fixture
def run_dir(tmp_path) -> Path:
    run = tmp_path / "run"
    annotations = run / results.ANNOTATIONS_DIR
    overview = run / results.VISUALIZATIONS_DIR / results.OVERVIEW_DIR
    regions = run / results.VISUALIZATIONS_DIR / results.REGIONS_DIR
    for directory in (annotations, overview, regions):
        directory.mkdir(parents=True)

    (annotations / "page000.json").write_text(json.dumps(annotation("page000", 2, legacy=99)))
    (annotations / "page001.json").write_text(json.dumps(annotation("page001", 0)))
    (overview / f"page000{results.OVERVIEW_SUFFIX}").write_bytes(PNG)
    (regions / "page000_001_RESTROOM.png").write_bytes(PNG)
    (regions / "page000_002_RESTROOM.png").write_bytes(PNG)
    (regions / "page001_001_LOBBY.png").write_bytes(PNG)
    return run


def test_every_annotated_page_is_listed_in_file_order(run_dir):
    assert [page.stem for page in results.pages(run_dir)] == ["page000", "page001"]


def test_the_room_count_comes_from_the_list_the_visualizer_draws(run_dir):
    """roomsRecognized, not the legacy rooms[]: the picture and the count must agree."""
    first, second = results.pages(run_dir)

    assert first.room_count == 2, "the legacy rooms[] list was read instead"
    assert second.room_count == 0


def test_a_room_carries_what_a_reader_needs_to_label_it(run_dir):
    room = results.pages(run_dir)[0].rooms[0]

    assert room.id == 0 and room.type == "RESTROOM" and room.name == "room 0"
    assert room.confidence == 0.66 and room.bbox == [1, 2, 3, 4]


def test_a_page_knows_whether_it_has_an_overview(run_dir):
    first, second = results.pages(run_dir)

    assert first.has_overview is True
    assert second.has_overview is False, "a page with no rooms is never drawn"


def test_a_pages_crops_are_its_own(run_dir):
    first, second = results.pages(run_dir)

    assert first.regions == ["page000_001_RESTROOM.png", "page000_002_RESTROOM.png"]
    assert second.regions == ["page001_001_LOBBY.png"]


def test_one_page_can_be_read_by_stem(run_dir):
    assert results.page(run_dir, "page000").room_count == 2
    assert results.page(run_dir, "page404") is None


def test_an_unreadable_page_is_empty_rather_than_fatal(run_dir):
    """One corrupt file must not take down the listing of every other page."""
    (run_dir / results.ANNOTATIONS_DIR / "page002.json").write_text("{ not json")

    pages = results.pages(run_dir)

    assert [page.stem for page in pages] == ["page000", "page001", "page002"]
    assert pages[2].room_count == 0 and pages[2].image_file is None


def test_a_run_without_annotations_lists_nothing(tmp_path):
    assert results.pages(tmp_path / "never-ran") == []


def test_a_document_name_with_brackets_still_finds_its_crops(run_dir):
    """Page stems are document names; `[` is a glob metacharacter."""
    stem = "SHEET [A1]"
    (run_dir / results.ANNOTATIONS_DIR / f"{stem}.json").write_text(
        json.dumps(annotation(stem, 1))
    )
    regions = run_dir / results.VISUALIZATIONS_DIR / results.REGIONS_DIR
    (regions / f"{stem}_001_LOBBY.png").write_bytes(PNG)

    page = results.page(run_dir, stem)

    assert page.regions == [f"{stem}_001_LOBBY.png"]


def test_an_artifact_path_that_leaves_the_run_is_refused(run_dir):
    with pytest.raises(ArtifactOutsideRun):
        results.artifact(run_dir, "..", "..", "etc", "passwd")


def test_an_absolute_artifact_path_is_refused(run_dir):
    with pytest.raises(ArtifactOutsideRun):
        results.artifact(run_dir, "/etc/passwd")


def test_a_page_stem_that_leaves_the_run_is_refused(run_dir):
    with pytest.raises(ArtifactOutsideRun):
        results.page(run_dir, "../../etc/passwd")


def test_the_overview_and_region_paths_are_the_files_on_disk(run_dir):
    assert results.overview(run_dir, "page000").read_bytes() == PNG
    assert results.region(run_dir, "page000_001_RESTROOM.png").read_bytes() == PNG


# --- room combine ------------------------------------------------------------------

def _combined_page(stem: str) -> dict:
    return {
        "image_file": f"{stem}.png",
        "rooms": [
            {"id": 0, "name": "room 0", "type": "RESTROOM", "label_bbox": [1, 2, 3, 4],
             "extent": {"bbox": [0, 0, 9, 9], "score": 0.8, "source": "xmarva"}},
            {"id": 1, "name": "room 1", "type": "RESTROOM", "label_bbox": [5, 6, 7, 8], "extent": None},
        ],
        "unnamed_rooms": [{"bbox": [10, 10, 20, 20], "score": 0.6, "source": "xmarva", "labels_inside": 2}],
        "counts": {"rooms": 2, "rooms_with_extent": 1, "unnamed_rooms": 1},
    }


def _combine(run_dir: Path, stem: str = "page000", picture: bool = True) -> None:
    out = run_dir / results.COMBINE_DIR
    (out / results.COMBINE_OVERVIEW_DIR).mkdir(parents=True, exist_ok=True)
    (out / f"{stem}.json").write_text(json.dumps(_combined_page(stem)))
    if picture:
        (out / results.COMBINE_OVERVIEW_DIR / f"{stem}{results.COMBINE_OVERVIEW_SUFFIX}").write_bytes(PNG)


def test_a_combined_page_reads_names_label_boxes_extents_and_unnamed_rooms(run_dir):
    _combine(run_dir)

    page = results.combined(run_dir, "page000")

    assert page.extent_source == "xmarva" and page.has_overview
    named, label_only = page.rooms
    assert named.extent_bbox == [0, 0, 9, 9] and named.label_bbox == [1, 2, 3, 4]
    assert label_only.extent_bbox is None and label_only.extent_score is None
    assert page.unnamed_rooms == [results.UnnamedRoom([10, 10, 20, 20], 0.6, 2)]


def test_a_page_lists_its_combined_count_only_when_it_was_combined(run_dir):
    _combine(run_dir, "page000", picture=False)

    first, second = results.pages(run_dir)

    assert first.combined_room_count == 3 and first.has_combined_overview is False
    assert second.combined_room_count is None and second.has_combined_overview is False


def test_a_run_without_room_combine_reads_exactly_as_before(run_dir):
    page = results.page(run_dir, "page000")
    assert results.combined(run_dir, "page000") is None
    assert page.combined_room_count is None and page.room_count == 2


def test_the_combine_summary_is_never_read_as_a_page(run_dir):
    _combine(run_dir)
    (run_dir / results.COMBINE_DIR / results.COMBINE_SUMMARY_FILE).write_text("{}")
    assert results.combined(run_dir, "summary") is None


def test_an_unreadable_combined_page_reads_as_empty_not_fatal(run_dir):
    _combine(run_dir)
    (run_dir / results.COMBINE_DIR / "page000.json").write_text("{not json")
    page = results.combined(run_dir, "page000")
    assert page.rooms == [] and page.unnamed_rooms == [] and page.extent_source is None


def test_a_combined_stem_that_escapes_the_run_is_refused(run_dir):
    with pytest.raises(ArtifactOutsideRun):
        results.combined(run_dir, "../../etc/passwd")
    with pytest.raises(ArtifactOutsideRun):
        results.combined_overview(run_dir, "../../x")
