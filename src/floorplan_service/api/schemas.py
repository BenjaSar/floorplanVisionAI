from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

from ..jobs import Job, JobStatus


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

    @classmethod
    def from_job(cls, job: Job) -> "JobResponse":
        return cls(
            id=job.id,
            status=job.status,
            exit_code=job.exit_code,
            verdict=job.verdict,
            error=job.error,
        )
