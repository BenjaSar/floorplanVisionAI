import logging
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from ..releases import RUN_DIR, ReleaseCli
from ..visualize import VisualizationResult, VisualizeCli
from .models import Job, JobStatus

logger = logging.getLogger(__name__)

# One run fills the GPU: the 8B model alone occupies the whole card. The
# pipeline's own run lock enforces the same limit across processes; this makes
# the queue explicit inside this one.
MAX_CONCURRENT_RUNS = 1


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class NoRunToDraw(ValueError):
    """This job never produced a valid release, so there is nothing to draw."""


class JobRunner:
    """Runs submitted jobs one at a time and reports their state.

    State is in memory. A restart forgets every job, but not its files: the
    run, the verdict, the logs and the pictures stay under the job's own
    directory.

    The visualizer is not optional. A run whose pictures are drawn only when
    someone remembers to ask is how the pipeline spent months writing
    annotations nobody looked at.
    """

    def __init__(
        self,
        release: ReleaseCli,
        runs_root: Path,
        visualize: VisualizeCli,
        clock: Callable[[], datetime] = utc_now,
    ):
        self._release = release
        self._visualize = visualize
        self._runs_root = runs_root
        self._clock = clock
        self._executor = ThreadPoolExecutor(
            max_workers=MAX_CONCURRENT_RUNS, thread_name_prefix="pipeline-job"
        )
        self._jobs: Dict[str, Job] = {}
        self._futures: Dict[str, Future] = {}
        self._lock = threading.Lock()

    def submit(self, input_dir: Path) -> Job:
        job_id = uuid.uuid4().hex
        workdir = self._runs_root / job_id
        workdir.mkdir(parents=True)
        job = Job(id=job_id, input_dir=input_dir, workdir=workdir)
        with self._lock:
            self._jobs[job_id] = job
            self._futures[job_id] = self._executor.submit(self._execute, job_id)
            return replace(job)

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            job = self._jobs.get(job_id)
            return replace(job) if job is not None else None

    def wait(self, job_id: str, timeout: Optional[float] = None) -> Job:
        """Block until the job finishes. KeyError if the id is unknown."""
        self._futures[job_id].result(timeout)
        return self.get(job_id)

    def visualize(self, job_id: str) -> Job:
        """Draw a finished run again, and report how that went.

        A drawing that failed used to cost the whole run to recover: the
        detections were on disk and unreachable. Drawing is CPU work over
        files that already exist, so this runs here rather than on the queue
        the GPU shares -- a re-draw does not wait behind a run.

        KeyError if the id is unknown; NoRunToDraw if the job never produced
        a valid release.
        """
        job = self.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if not produced_a_release(job.exit_code, job.verdict):
            raise NoRunToDraw(f"job {job_id!r} produced no valid release to draw")
        self._update(job_id, visualization=self._draw(job))
        return self.get(job_id)

    def shutdown(self) -> None:
        """Drop queued jobs. A run already in flight is not stopped: it belongs
        to its own process and the pipeline's run lock still guards the GPU."""
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _execute(self, job_id: str) -> None:
        self._update(job_id, status=JobStatus.RUNNING, started_at=self._clock())
        job = self.get(job_id)
        try:
            result = self._release.run(job.input_dir, job.workdir)
        except Exception as exc:
            # A run that cannot even start must end FAILED with a reason, not
            # disappear into the executor's swallowed future.
            logger.exception("job %s could not run", job_id)
            self._update(
                job_id,
                status=JobStatus.FAILED,
                error=f"{type(exc).__name__}: {exc}",
                finished_at=self._clock(),
            )
            return
        visualization = (
            self._draw(job) if produced_a_release(result.exit_code, result.verdict) else None
        )
        self._update(
            job_id,
            status=JobStatus.SUCCEEDED if result.ok else JobStatus.FAILED,
            exit_code=result.exit_code,
            verdict=result.verdict,
            error=None if result.ok else result.log_tail,
            visualization=visualization,
            finished_at=self._clock(),
        )

    def _draw(self, job: Job) -> Dict[str, Any]:
        """Draw the finished run. Never fails the job that produced it.

        The detections are the product; the pictures are a view of them. A
        visualizer that cannot run leaves a succeeded job carrying the reason,
        not a failed job carrying nothing.
        """
        try:
            drawn = self._visualize.run(job.workdir / RUN_DIR, job.workdir)
        except Exception as exc:
            logger.exception("job %s produced no visualization", job.id)
            drawn = VisualizationResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        return drawn.as_dict()

    def _update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs[job_id]
            for name, value in fields.items():
                setattr(job, name, value)


def produced_a_release(exit_code: Optional[int], verdict: Optional[Dict[str, Any]]) -> bool:
    """Whether there is a valid run on disk worth drawing.

    Both conditions, not either: release.py exits 0 only when its postflight
    passed, and the verdict is what says so. Drawing a run that failed its
    postflight would put pictures of an invalid release in front of someone.

    Takes the two fields rather than a ReleaseResult because a re-draw asks
    the same question of a stored Job, and one definition cannot drift.
    """
    return exit_code == 0 and bool((verdict or {}).get("ok"))
