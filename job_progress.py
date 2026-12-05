"""Consistent average throughput and phase estimates for background jobs."""

import math


def _duration(seconds: int) -> str:
    hours, remainder = divmod(max(0, seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {seconds:02d}s"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def format_progress(done: int, total: int | None, elapsed: float, unit="entries") -> str:
    """Estimate the remaining work in this phase, using its average rate."""
    if unit not in ("entries", "bytes"):
        raise ValueError("Unsupported progress unit")
    if done <= 0 or not math.isfinite(elapsed) or elapsed < 0.1:
        return "Estimating speed and time left…"
    rate = done / elapsed
    if not math.isfinite(rate) or rate <= 0:
        return "Estimating speed and time left…"
    if unit == "bytes":
        scaled = rate
        for suffix in ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB"):
            if scaled < 1024 or suffix == "EiB":
                break
            scaled /= 1024
        speed = f"<0.1 {suffix}/s" if scaled < 0.1 else f"{scaled:,.1f} {suffix}/s"
    else:
        speed = ("<0.1 entries/s" if rate < 0.1 else
                 f"{rate:,.1f} entries/s" if rate < 10 else f"{rate:,.0f} entries/s")
    if total is None:
        return f"{speed} · Time left unknown"
    estimate = max(0, total - done) / rate
    if not math.isfinite(estimate):
        return f"{speed} · Time left unknown"
    return f"{speed} · About {_duration(math.ceil(estimate))} left"
