"""The page's arithmetic, fed the service's own response bodies.

`ui/run_view.py` imports neither Streamlit nor the service, so it is tested
with the service's dependencies alone.
"""

import pytest

import run_view


@pytest.mark.parametrize("done, total, expected", [
    (0, 4, 0.0), (1, 4, 0.25), (4, 4, 1.0),
    (0, 0, 0.0),   # before the run has listed its pages
    (5, 4, 1.0),   # never past full
])
def test_a_bar_is_done_over_total_and_never_divides_by_zero(done, total, expected):
    assert run_view.fraction(done, total) == expected


@pytest.mark.parametrize("seconds, expected", [
    (None, run_view.NO_TIME), (0, "0:00"), (59.9, "0:59"), (95, "1:35"), (3600, "1:00:00"),
    (2 * 3600 + 5 * 60 + 7, "2:05:07"),
])
def test_elapsed_time_reads_as_a_clock(seconds, expected):
    assert run_view.elapsed_text(seconds) == expected


def test_a_release_check_shows_its_name_and_outcome_and_never_its_paths():
    verdict = {"release": "r", "checks": {
        "adapter": {"ok": True, "path": "/srv/adapters/x"},
        "export_inputs": {"ok": False, "split_group_map": "/app/gt/split_group_map.json"},
    }}
    shown = run_view.release_checks(verdict)
    assert shown == [("adapter", True), ("export_inputs", False)]
    assert "/" not in repr(shown)


@pytest.mark.parametrize("verdict", [None, {}, {"ok": False, "log_tail": "ImportError"}])
def test_a_verdict_without_checks_shows_none(verdict):
    assert run_view.release_checks(verdict) == []


def page(stem, url=None):
    return {"stem": stem, "raw_overlay_url": url}


def test_the_latest_overlay_is_the_last_page_step_3_finished():
    progress = {"vlm_done_order": ["b", "a"], "pages": [page("a", "/a.png"), page("b", "/b.png")]}
    assert run_view.latest_overlay(progress) == ("a", "/a.png")


def test_a_finished_page_without_an_overlay_falls_back_to_the_one_before():
    progress = {"vlm_done_order": ["b", "a"], "pages": [page("a"), page("b", "/b.png")]}
    assert run_view.latest_overlay(progress) == ("b", "/b.png")


def test_there_is_no_overlay_before_the_first_page_is_done():
    assert run_view.latest_overlay({"vlm_done_order": [], "pages": [page("a", "/a.png")]}) is None
    assert run_view.latest_overlay({}) is None


def test_pages_set_aside_are_the_pages_never_sent_to_annotation():
    assert run_view.set_aside_count({"pages_total": 7, "pages_to_annotate": 6}) == 1
    assert run_view.set_aside_count({}) == 0


def test_drops_are_ranked_largest_first_and_zero_counts_are_left_out():
    rows = run_view.drop_rows({"geometric": 3, "low_ink": 0, "ocr_name_unresolved": 14, "a": 3})
    assert rows == [
        {"filter": "ocr_name_unresolved", "dropped": 14},
        {"filter": "a", "dropped": 3},
        {"filter": "geometric", "dropped": 3},
    ]
    assert run_view.drop_rows(None) == []


@pytest.mark.parametrize("skipped, expected", [
    ({"classified_skip": True, "skip_reason": "notes keyword"}, "classifier: notes keyword"),
    ({"classified_skip": True, "skip_reason": None}, "classifier: no reason recorded"),
    ({"classified_skip": False, "page_reason": "NO_ROOM_LABEL_CANDIDATES"},
     "NO_ROOM_LABEL_CANDIDATES"),
    ({"classified_skip": False, "page_reason": "POST_PROCESSING_FAILED", "error": "KeyError: x"},
     "POST_PROCESSING_FAILED: KeyError: x"),
    ({"classified_skip": False}, "no reason recorded"),
])
def test_a_set_aside_page_states_the_reason_the_run_recorded(skipped, expected):
    assert run_view.skip_reason(skipped) == expected


# --- room combine ------------------------------------------------------------------

from run_view import combine_summary, combined_room_rows  # noqa: E402


def test_a_combined_run_is_summarised_by_its_counts():
    verdict = {"room_combine": {"status": "ok", "pages": 2, "totals": {
        "rooms": 10, "rooms_with_extent": 6, "unnamed_rooms": 4, "zone_dropped": 3}}}
    status, sentence = combine_summary(verdict)
    assert status == "ok"
    assert sentence == ("2 page(s) combined: 10 named room(s), 6 with an extent; "
                        "4 unnamed room(s); 3 box(es) dropped in title blocks, tables and logos.")


def test_a_run_with_every_page_set_aside_says_so():
    verdict = {"room_combine": {"status": "ok", "detector_ran": False, "pages": 0,
                                "pages_set_aside": ["a_page000.png", "a_page001.png"], "totals": {}}}
    assert combine_summary(verdict) == ("ok", "No page left to combine: the pipeline set aside 2 page(s), "
                                              "and set-aside pages get no room extents.")


def test_a_verdict_from_before_the_set_aside_fields_reads_as_before():
    verdict = {"room_combine": {"status": "ok", "pages": 0, "totals": {}}}
    assert combine_summary(verdict)[1].startswith("0 page(s) combined")


def test_layout_zone_drops_are_counted_with_the_zone_drops():
    verdict = {"room_combine": {"status": "ok", "pages": 1, "totals": {
        "rooms": 1, "rooms_with_extent": 1, "unnamed_rooms": 0, "zone_dropped": 3, "layout_zone_dropped": 2}}}
    assert combine_summary(verdict)[1].endswith("5 box(es) dropped in title blocks, tables and logos.")


@pytest.mark.parametrize("verdict, status, needle", [
    ({"room_combine": {"status": "failed", "reason": "xmarva_predict.py exited 1"}}, "failed", "exited 1"),
    ({"room_combine": {"status": "skipped", "reason": "--no-room-combine"}}, "skipped", "--no-room-combine"),
    ({"room_combine": {"status": "failed"}}, "failed", "no reason recorded"),
    ({"ok": True}, "absent", "no room-combine result"),
    (None, "absent", "no room-combine result"),
])
def test_a_step_that_did_not_combine_says_why(verdict, status, needle):
    got_status, sentence = combine_summary(verdict)
    assert got_status == status and needle in sentence


def test_the_detector_paths_of_a_failed_check_never_reach_the_page():
    verdict = {"room_combine": {"status": "failed", "reason": "the pinned detector is not usable",
                                "detector": {"python": {"path": "/srv/secret/env/bin/python"}}}}
    assert "/srv/secret" not in combine_summary(verdict)[1]


def test_combined_rows_list_named_rooms_then_unnamed_ones():
    rows = combined_room_rows({
        "rooms": [{"name": "WC", "type": "RESTROOM", "label_bbox": [1, 1, 2, 2],
                   "extent_bbox": [0, 0, 5, 5], "extent_score": 0.9},
                  {"name": "HALL", "type": "CORRIDOR", "label_bbox": [3, 3, 4, 4],
                   "extent_bbox": None, "extent_score": None}],
        "unnamed_rooms": [{"bbox": [6, 6, 9, 9], "score": 0.7, "labels_inside": 0}],
    })
    assert [(r["name"], r["type"], r["extent"]) for r in rows] == [
        ("WC", "RESTROOM", "yes"), ("HALL", "CORRIDOR", "no"), (None, "unnamed", "yes")]


def test_no_combined_body_is_no_rows():
    assert combined_room_rows(None) == [] and combined_room_rows({}) == []
