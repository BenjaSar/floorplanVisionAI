from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Any, Dict

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from ..jobs import JobRunner
from ..releases import ReleaseCli
from ..settings import InputOutsideRoot, Settings
from .schemas import JobRequest, JobResponse


def create_app(settings: Settings, releases: ReleaseCli, jobs: JobRunner) -> FastAPI:
    """Wire the routes to their collaborators. Tests pass fakes; `build_app` passes the real ones."""

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        jobs.shutdown()

    app = FastAPI(title="floorplan-service", lifespan=lifespan)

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
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, f"no job {job_id!r}")
        return JobResponse.from_job(job)

    return app


def build_app() -> FastAPI:
    """Application factory for `uvicorn --factory`: settings come from the environment."""
    settings = Settings.from_env()
    releases = ReleaseCli(settings.release_script, settings.adapter_root)
    jobs = JobRunner(releases, settings.runs_root)
    return create_app(settings, releases, jobs)
