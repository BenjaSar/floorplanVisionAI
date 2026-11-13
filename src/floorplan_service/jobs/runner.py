import logging
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Optional

from ..releases import ReleaseCli
from .models import Job, JobStatus

logger = logging.getLogger(__name__)

# One run fills the GPU: the 8B model alone occupies the whole card. The
# pipeline's own run lock enforces the same limit across processes; this makes
# the queue explicit inside this one.
MAX_CONCURRENT_RUNS = 1


class JobRunner:
    """Runs submitted jobs one at a time and reports their state.

    State is in memory. A restart forgets every job, but not its files: the
    run, the verdict and the log stay under the job's own directory.
    """

    def __init__(self, release: ReleaseCli, runs_root: Path):
        self._release = release
        self._runs_root = runs_root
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

    def shutdown(self) -> None:
        """Drop queued jobs. A run already in flight is not stopped: it belongs
        to its own process and the pipeline's run lock still guards the GPU."""
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _execute(self, job_id: str) -> None:
        self._update(job_id, status=JobStatus.RUNNING)
        job = self.get(job_id)
        try:
            result = self._release.run(job.input_dir, job.workdir)
        except Exception as exc:
            # A run that cannot even start must end FAILED with a reason, not
            # disappear into the executor's swallowed future.
            logger.exception("job %s could not run", job_id)
            self._update(job_id, status=JobStatus.FAILED, error=f"{type(exc).__name__}: {exc}")
            return
        self._update(
            job_id,
            status=JobStatus.SUCCEEDED if result.ok else JobStatus.FAILED,
            exit_code=result.exit_code,
            verdict=result.verdict,
            error=None if result.ok else result.log_tail,
        )

    def _update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs[job_id]
            for name, value in fields.items():
                setattr(job, name, value)
