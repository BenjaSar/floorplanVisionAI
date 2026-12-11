"""What a finished run has to show: its pages, their rooms, their pictures.

Reads the run directory the pipeline wrote. Nothing here parses model output
or recomputes anything -- a second opinion about what a run contains is a
second thing that can disagree with the run.

One field choice matters. A page JSON carries the same rooms twice, in two
box conventions: `roomsRecognized[].coordinates.bbox` is xyxy, and the legacy
`rooms[].bbox` is xywh. `visualize_bbox.py` draws `roomsRecognized`, so this
reads `roomsRecognized` too. Reading the other list would put a room count and
a picture side by side that were derived from different lists.

The boxes are label-sized, not room-sized (`box_convention: "label"`): they
bound the room's text, not its walls. Callers that render them must say so.

The combined result (`room_combine/`, written by release.py's room-combine
step) is read as written too: each named room keeps its label box and gains an
xmarva extent box when one was attached, and boxes no single label claimed are
unnamed rooms. Its directory exists only when the step succeeded, so a page
without a combined file is a run that was not combined, not an empty result.
"""

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

from .run_layout import (
    ANNOTATIONS_DIR,
    COMBINE_DIR,
    COMBINE_OVERVIEW_DIR,
    COMBINE_OVERVIEW_SUFFIX,
    COMBINE_SUMMARY_FILE,
    DROPPED_DIR,
    OVERVIEW_DIR,
    OVERVIEW_SUFFIX,
    REGIONS_DIR,
    RUN_MANIFEST_GLOB,
    SKIPPED_DIR,
    VISUALIZATIONS_DIR,
)


class ArtifactOutsideRun(ValueError):
    """A requested artifact resolves to somewhere other than under the run."""


@dataclass(frozen=True)
class Room:
    id: Optional[int]
    type: Optional[str]
    name: Optional[str]
    confidence: Optional[float]
    bbox: Optional[List[int]]


@dataclass(frozen=True)
class CombinedRoom:
    """A named room: its label box always, its extent box when xmarva gave one."""

    id: Optional[int]
    type: Optional[str]
    name: Optional[str]
    label_bbox: Optional[List[float]]
    extent_bbox: Optional[List[float]]
    extent_score: Optional[float]


@dataclass(frozen=True)
class UnnamedRoom:
    """A kept xmarva room box no single room label claimed."""

    bbox: Optional[List[float]]
    score: Optional[float]
    labels_inside: Optional[int]


@dataclass(frozen=True)
class CombinedPage:
    stem: str
    extent_source: Optional[str]
    rooms: List[CombinedRoom]
    unnamed_rooms: List[UnnamedRoom]
    counts: Dict[str, int]
    has_overview: bool


@dataclass(frozen=True)
class Page:
    stem: str
    image_file: Optional[str]
    room_count: int
    has_overview: bool
    regions: List[str]
    rooms: List[Room]
    # None when the run has no combined result for this page.
    combined_room_count: Optional[int] = None
    has_combined_overview: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def pages(run_dir: Path) -> List[Page]:
    """Every annotated page of a run, in file order.

    A run with no annotation directory yields nothing rather than raising: a
    job can succeed with every page skipped, and that is a result to report,
    not an error to handle.
    """
    annotations = Path(run_dir) / ANNOTATIONS_DIR
    if not annotations.is_dir():
        return []
    return [_page(run_dir, path) for path in sorted(annotations.glob("*.json"))]


@dataclass(frozen=True)
class SkippedPage:
    """A page that reached no processed annotation, and every reason on disk for it.

    Two writers, read as they wrote:
      - the run manifest's `image_status` (end of run): `classified_skip` and
        `skip_reason` when the page classifier set the page aside;
      - `dropped_page_attribution/<stem>.json` (STEP 4): `page_reason`, the
        drops per filter, and `error` when post-processing raised.
    A field neither wrote stays None or empty; nothing is filled in here.
    """

    stem: str
    image_file: Optional[str]
    has_image: bool
    classified_skip: bool
    skip_reason: Optional[str]
    page_reason: Optional[str]
    drop_attribution: Dict[str, int]
    error: Optional[str]


def skipped(run_dir: Path) -> List[SkippedPage]:
    """Every page set aside in `skipped_pages/` or recorded as dropped, by stem."""
    run_dir = Path(run_dir)
    images = {path.stem: path.name for path in _files(run_dir / SKIPPED_DIR)}
    records = {path.stem: _read(path) for path in _files(run_dir / DROPPED_DIR, "*.json")}
    statuses = _image_statuses(run_dir)
    listed = []
    for stem in sorted(images.keys() | records.keys()):
        record = records.get(stem, {})
        image_file = images.get(stem) or record.get("image_file")
        status = statuses.get(image_file or "", {})
        listed.append(SkippedPage(
            stem=stem,
            image_file=image_file,
            has_image=stem in images,
            classified_skip=bool(status.get("classified_skip")),
            skip_reason=status.get("skip_reason"),
            page_reason=record.get("page_reason"),
            drop_attribution=dict(record.get("drop_attribution") or {}),
            error=record.get("error"),
        ))
    return listed


def skipped_image(run_dir: Path, name: str) -> Path:
    """A set-aside page's image, proven to be inside the run's skipped_pages/."""
    return within(Path(run_dir) / SKIPPED_DIR, name)


def page(run_dir: Path, stem: str) -> Optional[Page]:
    """One page by its stem, or None. The stem is checked, never trusted."""
    path = within(Path(run_dir) / ANNOTATIONS_DIR, f"{stem}.json")
    if not path.is_file():
        return None
    return _page(run_dir, path)


def combined(run_dir: Path, stem: str) -> Optional[CombinedPage]:
    """One page's combined rooms by its stem, or None. The stem is checked, never trusted."""
    path = within(Path(run_dir) / COMBINE_DIR, f"{stem}.json")
    if not path.is_file() or path.name == COMBINE_SUMMARY_FILE:
        return None
    page = _read(path)
    rooms = [_combined_room(entry) for entry in page.get("rooms", [])]
    unnamed = [
        UnnamedRoom(bbox=entry.get("bbox"), score=entry.get("score"), labels_inside=entry.get("labels_inside"))
        for entry in page.get("unnamed_rooms", [])
    ]
    sources = {room["extent"]["source"] for room in page.get("rooms", []) if room.get("extent")}
    sources |= {entry.get("source") for entry in page.get("unnamed_rooms", [])}
    return CombinedPage(
        stem=stem,
        extent_source=next(iter(sources)) if len(sources) == 1 else None,
        rooms=rooms,
        unnamed_rooms=unnamed,
        counts=dict(page.get("counts") or {}),
        has_overview=combined_overview(run_dir, stem).is_file(),
    )


def combined_overview(run_dir: Path, stem: str) -> Path:
    """A page's combined picture, proven to be inside the run's room_combine/."""
    return within(Path(run_dir) / COMBINE_DIR, COMBINE_OVERVIEW_DIR, f"{stem}{COMBINE_OVERVIEW_SUFFIX}")


def artifact(run_dir: Path, *parts: str) -> Path:
    """The path of a visualization artifact, proven to be inside the run.

    Resolved before it is compared, so `..`, an absolute part and a symlink
    that leaves the run all land outside it and are refused alike.
    """
    return within(Path(run_dir) / VISUALIZATIONS_DIR, *parts)


def overview(run_dir: Path, stem: str) -> Path:
    return artifact(run_dir, OVERVIEW_DIR, f"{stem}{OVERVIEW_SUFFIX}")


def region(run_dir: Path, name: str) -> Path:
    return artifact(run_dir, REGIONS_DIR, name)


def _page(run_dir: Path, path: Path) -> Page:
    annotation = _read(path)
    stem = path.stem
    rooms = [_room(entry) for entry in annotation.get("roomsRecognized", [])]
    merged = combined(run_dir, stem)
    return Page(
        stem=stem,
        image_file=annotation.get("image_file"),
        room_count=len(rooms),
        has_overview=overview(run_dir, stem).is_file(),
        regions=_regions(run_dir, stem),
        rooms=rooms,
        combined_room_count=None if merged is None else len(merged.rooms) + len(merged.unnamed_rooms),
        has_combined_overview=merged is not None and merged.has_overview,
    )


def _read(path: Path) -> Dict[str, Any]:
    """A page that cannot be parsed is reported as empty, not fatal.

    One unreadable file must not take down the listing of every other page.
    """
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        logger.warning("unreadable annotation %s: %s", path.name, exc)
        return {}


def _image_statuses(run_dir: Path) -> Dict[str, Dict[str, Any]]:
    """`image_status` from the run manifest, keyed by image file name.

    The manifest is written when the run ends; before that there is none, and
    a classifier skip carries no reason yet. Timestamped names sort in time, so
    the last is the newest.
    """
    manifests = sorted(_files(run_dir, RUN_MANIFEST_GLOB))
    if not manifests:
        return {}
    statuses = _read(manifests[-1]).get("image_status")
    return statuses if isinstance(statuses, dict) else {}


def _files(directory: Path, pattern: str = "*") -> List[Path]:
    if not directory.is_dir():
        return []
    return [path for path in directory.glob(pattern) if path.is_file()]


def _room(entry: Dict[str, Any]) -> Room:
    coordinates = entry.get("coordinates") or {}
    return Room(
        id=entry.get("id"),
        type=entry.get("type"),
        name=entry.get("name"),
        confidence=entry.get("confidence"),
        bbox=coordinates.get("bbox"),
    )


def _combined_room(entry: Dict[str, Any]) -> CombinedRoom:
    extent = entry.get("extent") or {}
    return CombinedRoom(
        id=entry.get("id"),
        type=entry.get("type"),
        name=entry.get("name"),
        label_bbox=entry.get("label_bbox"),
        extent_bbox=extent.get("bbox"),
        extent_score=extent.get("score"),
    )


def _regions(run_dir: Path, stem: str) -> List[str]:
    """Room crops belonging to one page.

    visualize_bbox.py names a crop `<stem>_<id>_<TYPE>.png`, so the page's own
    crops are the ones whose name starts with the stem.
    """
    directory = Path(run_dir) / VISUALIZATIONS_DIR / REGIONS_DIR
    if not directory.is_dir():
        return []
    return sorted(
        path.name for path in directory.glob(f"{glob_escape(stem)}_*.png") if path.is_file()
    )


def glob_escape(text: str) -> str:
    """Page stems are document names and carry `[` and `]`, which glob eats."""
    return text.replace("[", "[[]")


def within(root: Path, *parts: str) -> Path:
    base = root.resolve()
    candidate = base.joinpath(*parts).resolve()
    if not candidate.is_relative_to(base):
        raise ArtifactOutsideRun(f"{'/'.join(parts)!r} is outside the run")
    return candidate
