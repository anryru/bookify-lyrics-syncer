from __future__ import annotations

import time
from typing import Callable


def clamp_fraction(value: float) -> float:
    return min(max(float(value), 0.0), 1.0)


def format_progress_bar(fraction: float, width: int = 20) -> str:
    """Render a fixed-width, log-friendly progress bar."""

    width = max(int(width), 1)
    filled = int(round(clamp_fraction(fraction) * width))
    return "[" + "#" * filled + "." * (width - filled) + "]"


def format_bytes(value: int | float) -> str:
    size = max(float(value), 0.0)
    units = ("B", "KB", "MB", "GB", "TB")
    for unit in units:
        if size < 1000.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1000.0
    return f"{size:.1f} TB"


def format_duration(seconds: float) -> str:
    total = max(int(round(float(seconds))), 0)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{secs:02d}s"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


class ProgressThrottle:
    """Rate limiter for periodic console progress lines."""

    def __init__(
        self,
        *,
        interval_seconds: float = 10.0,
        percent_step: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval_seconds = interval_seconds
        self.percent_step = percent_step
        self._clock = clock
        self._last_time: float | None = None
        self._last_percent: float | None = None

    def allow(self, fraction: float, *, force: bool = False) -> bool:
        value = clamp_fraction(fraction)
        percent = value * 100.0
        now = self._clock()
        allowed = (
            force
            or self._last_time is None
            or self._last_percent is None
            or now - self._last_time >= self.interval_seconds
            or percent - self._last_percent >= self.percent_step
        )
        if allowed:
            self._last_time = now
            self._last_percent = percent
        return allowed
