"""How far a run in flight has got, read from the files it is writing.

The pipeline has no progress API and this service does not import it. It does
write three things as it goes, and each is read here as written:

  - the page images: STEP 1 puts every page in `images/`; the page classifier
    (STEP 1b) moves the pages it rejects to `skipped_pages/` before any
    annotation starts, and STEP 4 moves pages that ended with no rooms there too;
  - `run_metrics.jsonl`: one row per page per stage, flushed as each page
    finishes -- `vlm_annotation` in STEP 3 and `sft_filter` in STEP 4;
  - the console: every step opens with a `STEP <n>: <title>` line.

Nothing here predicts. The list of steps is the list of headers the run has
printed so far, not a list this service keeps of what the pipeline should do,
so a step the pipeline adds or drops shows up as it is.
"""

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .results import within
from .run_layout import (
    DEBUG_OVERLAYS_DIR,
    IMAGES_DIR,
    RAW_OVERLAY_SUFFIX,
    RUN_METRICS_FILE,
    SKIPPED_DIR,
)

logger = logging.getLogger(__name__)

# `_print_step` prints the title alone on its line, between two rules.
STEP_HEADER = re.compile(rb"^STEP [^:\r\n]+:[^\r\n]*$", re.MULTILINE)

# The two per-page stages `_emit_metric` records, and its run summary row.
VLM_STAGE = "vlm_annotation"
FILTER_STAGE = "sft_filter"
SUMMARY_STAGE = "drop_attribution_totals"

# A PNG opens with this signature and closes with an empty IEND chunk, whose
# CRC is fixed: length 0, type IEND, CRC AE 42 60 82 (PNG spec, 5.2 and 11.2.5).
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"


@dataclass(frozen=True)
class StageResult:
    """One page's row for one stage, as `_emit_metric` wrote it."""

    outcome: str
    reject_reason: str
    room_count_out: int


@dataclass(frozen=True)
class PageProgress:
    stem: str
    # In skipped_pages/ right now: set aside by the classifier, or by STEP 4.
    skipped: bool
    vlm: Optional[StageResult]
    filter: Optional[StageResult]
    has_raw_overlay: bool

    @property
    def set_aside_before_annotation(self) -> bool:
        """Moved out before STEP 3 ever saw it: the page classifier's doing.

        STEP 4 only moves pages that STEP 3 annotated, and those carry a row.
        """
        return self.skipped and self.vlm is None and self.filter is None


@dataclass(frozen=True)
class Progress:
    steps: List[str]
    pages: List[PageProgress]
    # Pages in the order STEP 3 finished them; the last is the newest.
    vlm_done_order: List[str]
    # Drops per filter over the whole run. None until the run has written it.
    drop_attribution: Optional[Dict[str, int]]

    @property
    def pages_total(self) -> int:
        return len(self.pages)

    @property
    def pages_to_annotate(self) -> int:
        return sum(1 for page in self.pages if not page.set_aside_before_annotation)

    @property
    def vlm_done(self) -> int:
        return sum(1 for page in self.pages if page.vlm is not None)

    @property
    def filter_done(self) -> int:
        return sum(1 for page in self.pages if page.filter is not None)


def read(run_dir: Path, log_path: Path) -> Progress:
    """The run's progress as of now. A run that has not started reads as empty."""
    run_dir = Path(run_dir)
    rows = _latest_rows(run_dir / RUN_METRICS_FILE)
    skipped = _stems(run_dir / SKIPPED_DIR)
    stems = sorted(_stems(run_dir / IMAGES_DIR) | skipped)
    pages = [
        PageProgress(
            stem=stem,
            skipped=stem in skipped,
            vlm=rows.stages.get((stem, VLM_STAGE)),
            filter=rows.stages.get((stem, FILTER_STAGE)),
            has_raw_overlay=raw_overlay(run_dir, stem).is_file(),
        )
        for stem in stems
    ]
    return Progress(
        steps=steps(log_path),
        pages=pages,
        vlm_done_order=rows.vlm_order,
        drop_attribution=rows.summary,
    )


def raw_overlay(run_dir: Path, stem: str) -> Path:
    """Where STEP 3 draws a page's raw VLM boxes, proven to be inside the run.

    Raises ArtifactOutsideRun for a stem that would leave `debug_overlays/`.
    """
    return within(Path(run_dir) / DEBUG_OVERLAYS_DIR, f"{stem}{RAW_OVERLAY_SUFFIX}")


def finished_png(path: Path) -> Optional[bytes]:
    """The file's bytes if it is a whole PNG, else None.

    STEP 3 writes each overlay in place while this service may be reading it.
    Streaming a file that is still growing breaks the response (its declared
    length no longer matches), and a file cut short is a broken picture. A PNG
    is whole once its last chunk, IEND, has been written (PNG spec, 11.2.5).
    """
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    if data.startswith(PNG_SIGNATURE) and data.endswith(PNG_END):
        return data
    return None


def steps(log_path: Path) -> List[str]:
    """Every step header the run has printed so far, in order."""
    try:
        data = Path(log_path).read_bytes()
    except FileNotFoundError:
        return []
    return [match.decode("utf-8", errors="replace") for match in STEP_HEADER.findall(data)]


@dataclass
class _Rows:
    stages: Dict[tuple, StageResult]
    vlm_order: List[str]
    summary: Optional[Dict[str, int]]


def _latest_rows(path: Path) -> _Rows:
    """The last row per (page, stage), STEP 3's finishing order, and the summary.

    The last row wins: a page whose VLM call failed gets an `error` row and is
    then annotated from OCR, and what it ended as is what matters.
    """
    rows = _Rows(stages={}, vlm_order=[], summary=None)
    for record in _records(path):
        stage = record.get("stage")
        if stage == SUMMARY_STAGE:
            rows.summary = dict(record.get("drop_attribution") or {})
            continue
        stem = record.get("page_id")
        if not isinstance(stem, str) or stage not in (VLM_STAGE, FILTER_STAGE):
            continue
        rows.stages[(stem, stage)] = StageResult(
            outcome=str(record.get("outcome", "")),
            reject_reason=str(record.get("reject_reason", "")),
            room_count_out=int(record.get("room_count_out") or 0),
        )
        if stage == VLM_STAGE:
            if stem in rows.vlm_order:
                rows.vlm_order.remove(stem)
            rows.vlm_order.append(stem)
    return rows


def _records(path: Path) -> Iterator[Dict[str, Any]]:
    """Each complete JSON object in the file.

    The pipeline is appending while this reads, so the last line can be half
    written. It is skipped now and read whole on the next call.
    """
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def _stems(directory: Path) -> set:
    if not directory.is_dir():
        return set()
    return {path.stem for path in directory.iterdir() if path.is_file()}
