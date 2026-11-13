from dataclasses import dataclass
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
