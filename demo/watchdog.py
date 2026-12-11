"""Whether a value the page shows has stopped changing. Pure.

While a run is in flight the UI's elapsed time changes on every refresh. A page
whose elapsed time has not changed for longer than any refresh takes has
stopped refreshing -- measured 2026-12-09: a recording froze 5:34 into a run
while host memory ran out, and showed that frame for the rest of the run.
"""

from typing import Optional


class Stall:
    def __init__(self, limit_seconds: float):
        if limit_seconds <= 0:
            raise ValueError(f"limit must be positive, got {limit_seconds}")
        self._limit = limit_seconds
        self._value: Optional[str] = None
        self._since: Optional[float] = None

    def seen(self, value: Optional[str], now: float) -> bool:
        """Record what the page shows now; True once it has not changed for the limit.

        `None` is "could not be read", which is no change: a frozen page is
        also one whose text cannot be read.
        """
        if self._since is None or (value is not None and value != self._value):
            self._value, self._since = value, now
            return False
        return now - self._since >= self._limit

    def reset(self) -> None:
        self._value, self._since = None, None
