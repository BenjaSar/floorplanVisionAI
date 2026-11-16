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
"""

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# The run-directory layout the pipeline writes (orchestration/pipeline.py)
# and visualize_bbox.py extends.
ANNOTATIONS_DIR = "processed_annotations"
VISUALIZATIONS_DIR = "visualizations"
OVERVIEW_DIR = "overview"
REGIONS_DIR = "regions"
OVERVIEW_SUFFIX = "_overview.png"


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
class Page:
    stem: str
    image_file: Optional[str]
    room_count: int
    has_overview: bool
    regions: List[str]
    rooms: List[Room]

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


def page(run_dir: Path, stem: str) -> Optional[Page]:
    """One page by its stem, or None. The stem is checked, never trusted."""
    path = _within(Path(run_dir) / ANNOTATIONS_DIR, f"{stem}.json")
    if not path.is_file():
        return None
    return _page(run_dir, path)


def artifact(run_dir: Path, *parts: str) -> Path:
    """The path of a visualization artifact, proven to be inside the run.

    Resolved before it is compared, so `..`, an absolute part and a symlink
    that leaves the run all land outside it and are refused alike.
    """
    return _within(Path(run_dir) / VISUALIZATIONS_DIR, *parts)


def overview(run_dir: Path, stem: str) -> Path:
    return artifact(run_dir, OVERVIEW_DIR, f"{stem}{OVERVIEW_SUFFIX}")


def region(run_dir: Path, name: str) -> Path:
    return artifact(run_dir, REGIONS_DIR, name)


def _page(run_dir: Path, path: Path) -> Page:
    annotation = _read(path)
    stem = path.stem
    rooms = [_room(entry) for entry in annotation.get("roomsRecognized", [])]
    return Page(
        stem=stem,
        image_file=annotation.get("image_file"),
        room_count=len(rooms),
        has_overview=overview(run_dir, stem).is_file(),
        regions=_regions(run_dir, stem),
        rooms=rooms,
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


def _room(entry: Dict[str, Any]) -> Room:
    coordinates = entry.get("coordinates") or {}
    return Room(
        id=entry.get("id"),
        type=entry.get("type"),
        name=entry.get("name"),
        confidence=entry.get("confidence"),
        bbox=coordinates.get("bbox"),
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


def _within(root: Path, *parts: str) -> Path:
    base = root.resolve()
    candidate = base.joinpath(*parts).resolve()
    if not candidate.is_relative_to(base):
        raise ArtifactOutsideRun(f"{'/'.join(parts)!r} is outside the run")
    return candidate
