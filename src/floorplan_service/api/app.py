import mimetypes
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable, Dict, List

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from .. import exports, progress, results
from ..exports import NothingToExport
from ..jobs import Job, JobRunner, JobStatus, NoRunToDraw, produced_a_release
from ..jobs.runner import utc_now
from ..releases import LOG_FILE, RUN_DIR, ReleaseCli
from ..results import ArtifactOutsideRun
from ..settings import InputOutsideRoot, Settings
from ..uploads import EmptyUpload, UnsupportedUpload, UploadStore
from ..visualize import VisualizeCli
from .schemas import (
    CombinedRoomListResponse,
    JobRequest,
    JobResponse,
    PageListResponse,
    PageSummary,
    ProgressResponse,
    RoomListResponse,
    RoomSummary,
    SkippedListResponse,
    SkippedPageSummary,
    UploadResponse,
)

PNG = "image/png"
ZIP = "application/zip"
FINISHED = (JobStatus.SUCCEEDED, JobStatus.FAILED)


def create_app(
    settings: Settings,
    releases: ReleaseCli,
    jobs: JobRunner,
    clock: Callable[[], Any] = utc_now,
) -> FastAPI:
    """Wire the routes to their collaborators. Tests pass fakes; `build_app` passes the real ones.

    `UploadStore` is built here rather than injected: it starts no process and
    holds no connection, so there is nothing about it a fake would make safer.
    `clock` is what elapsed time is measured against.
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

    def _existing(path_of: Callable[[], Path], what: str) -> Path:
        """A run file a route names: 400 if it leaves the run, 404 if it is absent."""
        try:
            path = path_of()
        except ArtifactOutsideRun as exc:
            raise HTTPException(HTTPStatus.BAD_REQUEST, str(exc))
        if not path.is_file():
            raise HTTPException(HTTPStatus.NOT_FOUND, f"no {what}")
        return path

    def _artifact(job_id: str, *parts: str) -> Path:
        """A visualization file of a job, proven to be inside that job's run."""
        run_dir = _job(job_id).workdir / RUN_DIR
        return _existing(
            lambda: results.artifact(run_dir, *parts), f"{'/'.join(parts)!r} for job {job_id!r}"
        )

    def _response(job: Job) -> JobResponse:
        return JobResponse.from_job(job, clock())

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
        return _response(jobs.submit(input_dir))

    @app.get("/jobs/{job_id}", response_model=JobResponse)
    def get_job(job_id: str) -> JobResponse:
        return _response(_job(job_id))

    @app.get("/jobs/{job_id}/progress", response_model=ProgressResponse)
    def get_progress(job_id: str) -> ProgressResponse:
        """How far the run has got, read from the files it is writing.

        Answers for a job in any state: a queued job reads as empty, a
        finished one as its final count.
        """
        job = _job(job_id)
        state = progress.read(job.workdir / RUN_DIR, job.workdir / LOG_FILE)
        return ProgressResponse.from_progress(job, state)

    @app.get("/jobs/{job_id}/pages/{stem}/raw_overlay.png")
    def get_raw_overlay(job_id: str, stem: str) -> Response:
        """STEP 3's raw VLM boxes on one page, served while the run is still going.

        Read whole and checked before it is sent: the pipeline may still be
        writing it, and a half-written overlay is answered as not drawn yet.
        """
        run_dir = _job(job_id).workdir / RUN_DIR
        what = f"raw overlay for page {stem!r}"
        image = progress.finished_png(_existing(lambda: progress.raw_overlay(run_dir, stem), what))
        if image is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, f"{what} is still being written")
        return Response(image, media_type=PNG)

    @app.get("/jobs/{job_id}/skipped", response_model=SkippedListResponse)
    def get_skipped(job_id: str) -> SkippedListResponse:
        """Every page that left no processed annotation, with each reason the run recorded."""
        job = _job(job_id)
        pages = results.skipped(job.workdir / RUN_DIR)
        return SkippedListResponse(
            job_id=job_id, pages=[SkippedPageSummary.from_page(job_id, page) for page in pages]
        )

    @app.get("/jobs/{job_id}/skipped/{name}")
    def get_skipped_image(job_id: str, name: str) -> FileResponse:
        run_dir = _job(job_id).workdir / RUN_DIR
        path = _existing(lambda: results.skipped_image(run_dir, name), f"skipped page {name!r}")
        media_type, _ = mimetypes.guess_type(path.name)
        return FileResponse(path, media_type=media_type or "application/octet-stream")

    @app.get("/jobs/{job_id}/export.zip")
    def get_export(job_id: str) -> FileResponse:
        """The run's per-page annotations and COCO splits, as written.

        Only for a finished job whose run is a valid release, for the reason a
        run is drawn only then: an archive of an invalid release would carry
        annotations that release.py refused.
        """
        job = _job(job_id)
        if job.status not in FINISHED:
            raise HTTPException(HTTPStatus.CONFLICT, f"job {job_id!r} has not finished")
        if not produced_a_release(job.exit_code, job.verdict):
            raise HTTPException(
                HTTPStatus.CONFLICT, f"job {job_id!r} produced no valid release to export"
            )
        try:
            path = exports.archive(job.workdir / RUN_DIR, job.workdir)
        except NothingToExport as exc:
            raise HTTPException(HTTPStatus.NOT_FOUND, str(exc))
        return FileResponse(path, media_type=ZIP, filename=f"{job_id}.zip")

    @app.post("/jobs/{job_id}/visualize", response_model=JobResponse)
    def redraw_job(job_id: str) -> JobResponse:
        """Draw this job's run again, and answer with how it went.

        Synchronous: the run is already on disk and drawing it is CPU work,
        so there is nothing to wait behind and nothing to poll for.
        """
        _job(job_id)
        try:
            return _response(jobs.visualize(job_id))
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

    @app.get("/jobs/{job_id}/pages/{stem}/combined", response_model=CombinedRoomListResponse)
    def get_combined_rooms(job_id: str, stem: str) -> CombinedRoomListResponse:
        """The page's rooms after the room-combine step: names, label boxes, extents, unnamed rooms.

        404 when the run has no combined result for the page -- the job's
        verdict (`room_combine`) says whether the step ran and why not.
        """
        job = _job(job_id)
        try:
            page = results.combined(job.workdir / RUN_DIR, stem)
        except ArtifactOutsideRun as exc:
            raise HTTPException(HTTPStatus.BAD_REQUEST, str(exc))
        if page is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, f"no combined rooms for page {stem!r} in job {job_id!r}")
        return CombinedRoomListResponse.from_page(job_id, page)

    @app.get("/jobs/{job_id}/pages/{stem}/combined.png")
    def get_combined_overview(job_id: str, stem: str) -> FileResponse:
        run_dir = _job(job_id).workdir / RUN_DIR
        path = _existing(lambda: results.combined_overview(run_dir, stem),
                         f"combined picture for page {stem!r} in job {job_id!r}")
        return FileResponse(path, media_type=PNG)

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
