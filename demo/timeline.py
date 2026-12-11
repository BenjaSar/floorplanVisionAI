"""Where the recording is cut, and how much its wait is sped up. Pure.

The recorder marks three moments on the video's own clock: when the wait for
the run begins, when the run has finished, and when the tour of the results
ends. Everything before the wait and after it plays in real time; the wait is
sped up by the smallest whole factor that brings the video within its limit.
"""

import math
from dataclasses import dataclass


class DoesNotFit(ValueError):
    """The real-time parts alone already exceed the limit; no speed-up can fix that."""


@dataclass(frozen=True)
class Marks:
    """Seconds from the start of the recorded video."""

    wait_start: float
    wait_end: float
    end: float

    def __post_init__(self):
        if not 0 <= self.wait_start <= self.wait_end <= self.end:
            raise ValueError(
                f"marks out of order: 0 <= {self.wait_start} <= {self.wait_end} <= {self.end}"
            )


@dataclass(frozen=True)
class Plan:
    marks: Marks
    speed: int

    @property
    def duration(self) -> float:
        """Length of the cut video, in seconds."""
        before = self.marks.wait_start
        wait = self.marks.wait_end - self.marks.wait_start
        after = self.marks.end - self.marks.wait_end
        return before + wait / self.speed + after


def plan(marks: Marks, max_seconds: float) -> Plan:
    """The slowest speed-up that fits the video in `max_seconds`."""
    real_time = marks.wait_start + (marks.end - marks.wait_end)
    budget = max_seconds - real_time
    if budget <= 0:
        raise DoesNotFit(
            f"{real_time:.1f} s play in real time, which leaves nothing of {max_seconds} s "
            "for the wait; shorten the recorder's holds"
        )
    wait = marks.wait_end - marks.wait_start
    return Plan(marks=marks, speed=max(1, math.ceil(wait / budget)))
