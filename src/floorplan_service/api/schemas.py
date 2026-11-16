from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from ..jobs import Job, JobStatus
from ..results import Page, Room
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

    @classmethod
    def from_job(cls, job: Job) -> "JobResponse":
        return cls(
            id=job.id,
            status=job.status,
            exit_code=job.exit_code,
            verdict=job.verdict,
            error=job.error,
            visualization=job.visualization,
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

    @classmethod
    def from_page(cls, job_id: str, page: Page) -> "PageSummary":
        base = f"/jobs/{job_id}/pages/{page.stem}"
        return cls(
            stem=page.stem,
            image_file=page.image_file,
            room_count=page.room_count,
            overview_url=f"{base}/overview.png" if page.has_overview else None,
            region_urls=[f"{base}/regions/{name}" for name in page.regions],
            rooms_url=f"{base}/rooms",
        )


class PageListResponse(BaseModel):
    job_id: str
    pages: List[PageSummary]


class RoomListResponse(BaseModel):
    stem: str
    # Stated on the wire so a client cannot present label boxes as room outlines.
    box_convention: str = "label"
    rooms: List[RoomSummary]
