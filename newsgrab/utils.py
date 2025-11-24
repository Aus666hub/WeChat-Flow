from __future__ import annotations

import hashlib
import time
from typing import Optional
from contextlib import contextmanager


def hash_id(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()[:16]


class RateLimiter:
    """Simple token-bucket-like limiter based on sleep intervals.
    qps: queries per second. If qps<=0, no limit.
    """

    def __init__(self, qps: float) -> None:
        self.qps = qps
        self._last = 0.0

    def wait(self) -> None:
        if self.qps and self.qps > 0:
            interval = 1.0 / self.qps
            now = time.time()
            elapsed = now - self._last
            if elapsed < interval:
                time.sleep(interval - elapsed)
            self._last = time.time()


def safe_truncate(s: Optional[str], max_len: int) -> Optional[str]:
    if s is None:
        return None
    if len(s) <= max_len:
        return s
    return s[: max(0, max_len - 1)] + "…"

