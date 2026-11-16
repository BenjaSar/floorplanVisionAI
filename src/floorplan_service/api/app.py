from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from .. import results
from ..jobs import Job, JobRunner, NoRunToDraw
from ..releases import RUN_DIR, ReleaseCli
from ..results import ArtifactOutsideRun
from ..settings import InputOutsideRoot, Settings
from ..uploads import EmptyUpload, UnsupportedUpload, UploadStore
from ..visualize import VisualizeCli
from .schemas import (
    JobRequest,
    JobResponse,
    PageListResponse,
    PageSummary,
    RoomListResponse,
    RoomSummary,
    UploadResponse,
)

PNG = "image/png"


def create_app(settings: Settings, releases: ReleaseCli, jobs: JobRunner) -> FastAPI:
    """Wire the routes to their collaborators. Tests pass fakes; `build_app` passes the real ones.

    `UploadStore` is built here rather than injected: it starts no process and
    holds no connection, so there is nothing about it a fake would make safer.
    """

    uploads = UploadStore(settings.input_root)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        jobs.shutdown()

    app = FastAPI(title="floorplan-service", lifespan=lifespan)

    def _job(job_id: str) -> Job:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, f"no job {job_id!r}")
        return job

    def _artifact(job_id: str, *parts: str) -> Path:
        """A visualization file of a job, proven to be inside that job's run."""
        job = _job(job_id)
        try:
            path = results.artifact(job.workdir / RUN_DIR, *parts)
        except ArtifactOutsideRun as exc:
            raise HTTPException(HTTPStatus.BAD_REQUEST, str(exc))
        if not path.is_file():
            raise HTTPException(HTTPStatus.NOT_FOUND, f"no {'/'.join(parts)!r} for job {job_id!r}")
        return path

    @app.get("/health")
    def health() -> Dict[str, str]:
        # Liveness only. The deep check is /release: it digests the adapter weights.
        return {"status": "ok"}

    @app.get("/release")
    def release() -> JSONResponse:
        # Plain `def`: FastAPI runs it in a worker thread, so the subprocess
        # and the weight digest do not block the event loop.
        result = releases.check()
        body: Dict[str, Any] = result.verdict or {
            "ok": False,
            "reason": f"release.py exited {result.exit_code} without a verdict",
            "log_tail": result.log_tail,
        }
        status = HTTPStatus.OK if result.ok else HTTPStatus.SERVICE_UNAVAILABLE
        return JSONResponse(body, status_code=status)

    @app.post("/uploads", status_code=HTTPStatus.CREATED, response_model=UploadResponse)
    def create_upload(files: List[UploadFile] = File(...)) -> UploadResponse:
        """Store floor plans and return the name `POST /jobs` takes."""
        try:
            upload = uploads.create([(file.filename, file.file) for file in files])
        except (EmptyUpload, UnsupportedUpload) as exc:
            raise HTTPException(HTTPStatus.BAD_REQUEST, str(exc))
        return UploadResponse.from_upload(upload)

    @app.post("/jobs", status_code=HTTPStatus.ACCEPTED, response_model=JobResponse)
    def create_job(request: JobRequest) -> JobResponse:
        try:
            input_dir = settings.resolve_input(request.input)
        except InputOutsideRoot as exc:
            raise HTTPException(HTTPStatus.BAD_REQUEST, str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(HTTPStatus.NOT_FOUND, str(exc))
        return JobResponse.from_job(jobs.submit(input_dir))

    @app.get("/jobs/{job_id}", response_model=JobResponse)
    def get_job(job_id: str) -> JobResponse:
        return JobResponse.from_job(_job(job_id))

    @app.post("/jobs/{job_id}/visualize", response_model=JobResponse)
    def redraw_job(job_id: str) -> JobResponse:
        """Draw this job's run again, and answer with how it went.

        Synchronous: the run is already on disk and drawing it is CPU work,
        so there is nothing to wait behind and nothing to poll for.
        """
        _job(job_id)
        try:
            return JobResponse.from_job(jobs.visualize(job_id))
        except NoRunToDraw as exc:
            raise HTTPException(HTTPStatus.CONFLICT, str(exc))

    @app.get("/jobs/{job_id}/pages", response_model=PageListResponse)
    def get_pages(job_id: str) -> PageListResponse:
        """Every annotated page of the run, with its room count and its pictures.

        An unfinished job, or one whose pages were all skipped, lists nothing.
        That is a result, not an error: the job's own status says which it is.
        """
        job = _job(job_id)
        pages = results.pages(job.workdir / RUN_DIR)
        return PageListResponse(
            job_id=job_id, pages=[PageSummary.from_page(job_id, page) for page in pages]
        )

    @app.get("/jobs/{job_id}/pages/{stem}/rooms", response_model=RoomListResponse)
    def get_rooms(job_id: str, stem: str) -> RoomListResponse:
        job = _job(job_id)
        try:
            page = results.page(job.workdir / RUN_DIR, stem)
        except ArtifactOutsideRun as exc:
            raise HTTPException(HTTPStatus.BAD_REQUEST, str(exc))
        if page is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, f"no page {stem!r} in job {job_id!r}")
        return RoomListResponse(
            stem=page.stem, rooms=[RoomSummary.from_room(room) for room in page.rooms]
        )

    @app.get("/jobs/{job_id}/pages/{stem}/overview.png")
    def get_overview(job_id: str, stem: str) -> FileResponse:
        return FileResponse(
            _artifact(job_id, results.OVERVIEW_DIR, f"{stem}{results.OVERVIEW_SUFFIX}"),
            media_type=PNG,
        )

    @app.get("/jobs/{job_id}/pages/{stem}/regions/{name}")
    def get_region(job_id: str, stem: str, name: str) -> FileResponse:
        # A crop is named `<stem>_<id>_<TYPE>.png` by visualize_bbox.py, so a
        # crop that does not carry this page's stem is not this page's crop.
        if not name.startswith(f"{stem}_"):
            raise HTTPException(HTTPStatus.NOT_FOUND, f"no crop {name!r} on page {stem!r}")
        return FileResponse(_artifact(job_id, results.REGIONS_DIR, name), media_type=PNG)

    return app


def build_app() -> FastAPI:
    """Application factory for `uvicorn --factory`: settings come from the environment."""
    settings = Settings.from_env()
    releases = ReleaseCli(settings.release_script, settings.adapter_root)
    visualize = VisualizeCli(settings.visualize_script, settings.pipeline_src)
    jobs = JobRunner(releases, settings.runs_root, visualize)
    return create_app(settings, releases, jobs)
