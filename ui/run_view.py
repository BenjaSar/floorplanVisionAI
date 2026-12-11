"""What the page shows, computed from the service's responses. No Streamlit, no HTTP.

Kept apart from `app.py` so the arithmetic of the page -- how full a bar is,
which overlay is the newest, why a page was set aside -- is tested without a
browser. Every input is a response body exactly as the service sends it.
"""

from typing import Any, Dict, List, Optional, Tuple

NO_TIME = "—"
NO_REASON = "no reason recorded"


def fraction(done: int, total: int) -> float:
    """How full a progress bar is. An empty denominator is an empty bar, never a division."""
    if total <= 0:
        return 0.0
    return min(max(done / total, 0.0), 1.0)


def elapsed_text(seconds: Optional[float]) -> str:
    """`m:ss`, or `h:mm:ss` past an hour. A job that has not started has no time."""
    if seconds is None:
        return NO_TIME
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def release_checks(verdict: Optional[Dict[str, Any]]) -> List[Tuple[str, bool]]:
    """Each check of a release verdict by name and outcome.

    Only the name and `ok` leave this function: a check's detail carries host
    paths, which a page shown to others must not print.
    """
    checks = (verdict or {}).get("checks") or {}
    return [(name, bool(check.get("ok"))) for name, check in checks.items()]


def latest_overlay(progress: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """(stem, url) of the newest page STEP 3 has drawn, or None before the first."""
    urls = {page["stem"]: page.get("raw_overlay_url") for page in progress.get("pages", [])}
    for stem in reversed(progress.get("vlm_done_order", [])):
        if urls.get(stem):
            return stem, urls[stem]
    return None


def set_aside_count(progress: Dict[str, Any]) -> int:
    """Pages the run moved out before annotating them."""
    return progress.get("pages_total", 0) - progress.get("pages_to_annotate", 0)


def drop_rows(drop_attribution: Optional[Dict[str, int]]) -> List[Dict[str, Any]]:
    """Drops per filter, largest first; filters that dropped nothing are left out."""
    counts = drop_attribution or {}
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [{"filter": name, "dropped": count} for name, count in ranked if count]


def skip_reason(page: Dict[str, Any]) -> str:
    """Why a page left no annotation, in the words the run recorded.

    The order is the order of the pipeline: the classifier sets a page aside
    before annotation; STEP 4 records a reason for a page it emptied, and an
    error for one it could not process. A page in skipped_pages/ with none of
    them says so rather than guessing: before the manifest is written that is
    expected, and in a finished run it means the run recorded no reason.
    """
    if page.get("classified_skip"):
        return f"classifier: {page.get('skip_reason') or NO_REASON}"
    recorded = [text for text in (page.get("page_reason"), page.get("error")) if text]
    return ": ".join(recorded) or NO_REASON


def combine_summary(verdict: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """(status, sentence) for the release's room-combine step, from the job's verdict.

    Status is the step's own: "ok", "failed", "skipped", or "absent" for a
    verdict that carries no block (a release from before the step). Only counts
    and the step's reason leave this function, never detector paths.
    """
    block = (verdict or {}).get("room_combine")
    if not block:
        return "absent", "This run has no room-combine result."
    status = block.get("status") or "absent"
    set_aside = len(block.get("pages_set_aside") or [])
    if status == "ok" and block.get("detector_ran") is False:
        return status, (
            f"No page left to combine: the pipeline set aside {set_aside} page(s), "
            "and set-aside pages get no room extents."
        )
    if status == "ok":
        totals = block.get("totals") or {}
        named = totals.get("rooms", 0)
        return status, (
            f"{block.get('pages', 0)} page(s) combined: {named} named room(s), "
            f"{totals.get('rooms_with_extent', 0)} with an extent; "
            f"{totals.get('unnamed_rooms', 0)} unnamed room(s); "
            f"{totals.get('zone_dropped', 0) + totals.get('layout_zone_dropped', 0)} "
            "box(es) dropped in title blocks, tables and logos."
        )
    return status, f"Room combine {status}: {block.get('reason') or NO_REASON}"


def combined_room_rows(combined: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per room of a combined page: named rooms first, then unnamed ones."""
    if not combined:
        return []
    rows = [
        {
            "name": room.get("name"),
            "type": room.get("type"),
            "extent": "yes" if room.get("extent_bbox") else "no",
            "extent_bbox": room.get("extent_bbox"),
            "label_bbox": room.get("label_bbox"),
            "score": room.get("extent_score"),
        }
        for room in combined.get("rooms", [])
    ]
    rows.extend(
        {
            "name": None,
            "type": "unnamed",
            "extent": "yes",
            "extent_bbox": room.get("bbox"),
            "label_bbox": None,
            "score": room.get("score"),
        }
        for room in combined.get("unnamed_rooms", [])
    )
    return rows
