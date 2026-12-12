"""
Tiny fixed-window rate limiter on Django's cache (the database cache, so no Redis).

Keys are hashed, so phone numbers or IPs never appear in the cache table.
The counter increment is not perfectly atomic under heavy parallel load; that is fine for
abuse protection (the reverse proxy adds a coarse limit, too).
"""

from __future__ import annotations

import hashlib
import time

from django.core.cache import cache


def _key(scope: str, ident: str, window: int) -> str:
    digest = hashlib.sha256(f"{scope}:{ident}".encode()).hexdigest()[:32]
    return f"rl:{scope}:{digest}:{int(time.time() // window)}"


def allow(scope: str, ident: str, *, limit: int, window_seconds: int) -> bool:
    """Count one hit; return False once more than `limit` hits happened in the current window."""
    if not ident:
        return True
    key = _key(scope, ident, window_seconds)
    cache.add(key, 0, timeout=window_seconds + 5)
    try:
        count = cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, timeout=window_seconds + 5)
        count = 1
    return count <= limit
