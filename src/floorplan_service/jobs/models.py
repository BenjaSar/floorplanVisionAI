from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass
class Job:
    id: str
    input_dir: Path
    workdir: Path
    status: JobStatus = JobStatus.QUEUED
    exit_code: Optional[int] = None
    verdict: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    # How drawing the run went. None until the run has finished; stays None
    # when the run failed, because there was nothing to draw. A job whose
    # pictures failed is still a succeeded job -- see JobRunner._execute.
    visualization: Optional[Dict[str, Any]] = None
    # When the worker picked the job up, and when it left it, in UTC. Both stay
    # None while the job is queued: a job waiting behind another has not
    # started spending GPU time.
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    def elapsed_seconds(self, now: datetime) -> Optional[float]:
        """Wall time the job has run for: to `now` while running, to its end after."""
        if self.started_at is None:
            return None
        return ((self.finished_at or now) - self.started_at).total_seconds()
