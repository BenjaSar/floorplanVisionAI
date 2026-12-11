from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from ..jobs import Job, JobStatus
from ..progress import PageProgress, Progress, StageResult
from ..results import CombinedPage, CombinedRoom, Page, Room, SkippedPage, UnnamedRoom
from ..uploads import Upload


class JobRequest(BaseModel):
    # A name under the service's input root, never a path the caller controls.
    # There is deliberately no output field: runs are written under the job's
    # own directory, so a caller cannot choose where the service writes.
    input: str = Field(min_length=1)


class JobResponse(BaseModel):
    id: str
    status: JobStatus
    exit_code: Optional[int] = None
    verdict: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    # None while the job is unfinished or its run was not a valid release.
    visualization: Optional[Dict[str, Any]] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    # Computed by the service from its own clock, so a client on another
    # machine shows the same elapsed time the server measured.
    elapsed_seconds: Optional[float] = None

    @classmethod
    def from_job(cls, job: Job, now: datetime) -> "JobResponse":
        return cls(
            id=job.id,
            status=job.status,
            exit_code=job.exit_code,
            verdict=job.verdict,
            error=job.error,
            visualization=job.visualization,
            started_at=job.started_at,
            finished_at=job.finished_at,
            elapsed_seconds=job.elapsed_seconds(now),
        )


class UploadResponse(BaseModel):
    """What was stored, and the name `POST /jobs` takes next."""

    input: str
    files: List[str]

    @classmethod
    def from_upload(cls, upload: Upload) -> "UploadResponse":
        return cls(input=upload.input, files=upload.files)


class RoomSummary(BaseModel):
    id: Optional[int] = None
    type: Optional[str] = None
    name: Optional[str] = None
    confidence: Optional[float] = None
    # xyxy, and label-sized: it bounds the room's text, not its walls.
    bbox: Optional[List[int]] = None

    @classmethod
    def from_room(cls, room: Room) -> "RoomSummary":
        return cls(
            id=room.id,
            type=room.type,
            name=room.name,
            confidence=room.confidence,
            bbox=room.bbox,
        )


class PageSummary(BaseModel):
    stem: str
    image_file: Optional[str] = None
    room_count: int
    # Absent when the page had no rooms: visualize_bbox.py draws nothing then.
    overview_url: Optional[str] = None
    region_urls: List[str] = []
    rooms_url: str
    # The room-combine result. All three are None for a page the run did not
    # combine (step skipped or failed, or a run made before the step existed).
    combined_room_count: Optional[int] = None
    combined_url: Optional[str] = None
    combined_overview_url: Optional[str] = None

    @classmethod
    def from_page(cls, job_id: str, page: Page) -> "PageSummary":
        base = f"/jobs/{job_id}/pages/{page.stem}"
        combined = page.combined_room_count is not None
        return cls(
            stem=page.stem,
            image_file=page.image_file,
            room_count=page.room_count,
            overview_url=f"{base}/overview.png" if page.has_overview else None,
            region_urls=[f"{base}/regions/{name}" for name in page.regions],
            rooms_url=f"{base}/rooms",
            combined_room_count=page.combined_room_count,
            combined_url=f"{base}/combined" if combined else None,
            combined_overview_url=f"{base}/combined.png" if page.has_combined_overview else None,
        )


class PageListResponse(BaseModel):
    job_id: str
    pages: List[PageSummary]


class RoomListResponse(BaseModel):
    stem: str
    # Stated on the wire so a client cannot present label boxes as room outlines.
    box_convention: str = "label"
    rooms: List[RoomSummary]


class CombinedRoomSummary(BaseModel):
    id: Optional[int] = None
    type: Optional[str] = None
    name: Optional[str] = None
    # xyxy. label_bbox bounds the room's text; extent_bbox (None when no box was
    # attached) is the room-sized box from the extent source.
    label_bbox: Optional[List[float]] = None
    extent_bbox: Optional[List[float]] = None
    extent_score: Optional[float] = None

    @classmethod
    def from_room(cls, room: CombinedRoom) -> "CombinedRoomSummary":
        return cls(
            id=room.id,
            type=room.type,
            name=room.name,
            label_bbox=room.label_bbox,
            extent_bbox=room.extent_bbox,
            extent_score=room.extent_score,
        )


class UnnamedRoomSummary(BaseModel):
    bbox: Optional[List[float]] = None
    score: Optional[float] = None
    # Room labels whose centre lies in the box (> 0: shared, or not the smallest box around one).
    labels_inside: Optional[int] = None

    @classmethod
    def from_room(cls, room: UnnamedRoom) -> "UnnamedRoomSummary":
        return cls(bbox=room.bbox, score=room.score, labels_inside=room.labels_inside)


class CombinedRoomListResponse(BaseModel):
    stem: str
    extent_source: Optional[str] = None
    rooms: List[CombinedRoomSummary]
    unnamed_rooms: List[UnnamedRoomSummary]
    counts: Dict[str, int]
    overview_url: Optional[str] = None

    @classmethod
    def from_page(cls, job_id: str, page: CombinedPage) -> "CombinedRoomListResponse":
        return cls(
            stem=page.stem,
            extent_source=page.extent_source,
            rooms=[CombinedRoomSummary.from_room(room) for room in page.rooms],
            unnamed_rooms=[UnnamedRoomSummary.from_room(room) for room in page.unnamed_rooms],
            counts=page.counts,
            overview_url=f"/jobs/{job_id}/pages/{page.stem}/combined.png" if page.has_overview else None,
        )


class StageSummary(BaseModel):
    outcome: str
    reject_reason: str
    room_count_out: int

    @classmethod
    def from_result(cls, result: Optional[StageResult]) -> Optional["StageSummary"]:
        if result is None:
            return None
        return cls(
            outcome=result.outcome,
            reject_reason=result.reject_reason,
            room_count_out=result.room_count_out,
        )


class PageProgressSummary(BaseModel):
    stem: str
    skipped: bool
    set_aside_before_annotation: bool
    vlm: Optional[StageSummary] = None
    filter: Optional[StageSummary] = None
    # STEP 3's raw VLM boxes on the page, available as soon as the page is done.
    raw_overlay_url: Optional[str] = None

    @classmethod
    def from_page(cls, job_id: str, page: PageProgress) -> "PageProgressSummary":
        return cls(
            stem=page.stem,
            skipped=page.skipped,
            set_aside_before_annotation=page.set_aside_before_annotation,
            vlm=StageSummary.from_result(page.vlm),
            filter=StageSummary.from_result(page.filter),
            raw_overlay_url=(
                f"/jobs/{job_id}/pages/{page.stem}/raw_overlay.png"
                if page.has_raw_overlay
                else None
            ),
        )


class ProgressResponse(BaseModel):
    job_id: str
    status: JobStatus
    # Step headers the run has printed so far, in order; the last is the current one.
    steps: List[str]
    pages_total: int
    pages_to_annotate: int
    vlm_done: int
    filter_done: int
    # Pages in the order STEP 3 finished them; the last is the newest.
    vlm_done_order: List[str]
    pages: List[PageProgressSummary]
    # Drops per filter over the run; None until the run has written it.
    drop_attribution: Optional[Dict[str, int]] = None

    @classmethod
    def from_progress(cls, job: Job, progress: Progress) -> "ProgressResponse":
        return cls(
            job_id=job.id,
            status=job.status,
            steps=progress.steps,
            pages_total=progress.pages_total,
            pages_to_annotate=progress.pages_to_annotate,
            vlm_done=progress.vlm_done,
            filter_done=progress.filter_done,
            vlm_done_order=progress.vlm_done_order,
            pages=[PageProgressSummary.from_page(job.id, page) for page in progress.pages],
            drop_attribution=progress.drop_attribution,
        )


class SkippedPageSummary(BaseModel):
    stem: str
    image_file: Optional[str] = None
    image_url: Optional[str] = None
    classified_skip: bool
    skip_reason: Optional[str] = None
    page_reason: Optional[str] = None
    drop_attribution: Dict[str, int] = {}
    error: Optional[str] = None

    @classmethod
    def from_page(cls, job_id: str, page: SkippedPage) -> "SkippedPageSummary":
        return cls(
            stem=page.stem,
            image_file=page.image_file,
            image_url=(
                f"/jobs/{job_id}/skipped/{page.image_file}"
                if page.has_image and page.image_file
                else None
            ),
            classified_skip=page.classified_skip,
            skip_reason=page.skip_reason,
            page_reason=page.page_reason,
            drop_attribution=page.drop_attribution,
            error=page.error,
        )


class SkippedListResponse(BaseModel):
    job_id: str
    pages: List[SkippedPageSummary]
