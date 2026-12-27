"""Cross-process locked cache primitives for ``FileBasedCache``.

Production uses Django's ``FileBasedCache`` shared across gunicorn workers in
one container.  Two quirks of ``FileBasedCache`` matter for rate limits:

1. ``FileBasedCache.add()`` is check-then-set (``has_key`` + ``set``) with no
   cross-process lock, so two concurrent requests can both succeed.
2. ``FileBasedCache`` inherits ``BaseCache.incr()``, which re-writes the key
   with ``default_timeout`` (300 s) instead of preserving the original expiry.

The helpers here serialize per-key operations with a fixed pool of sharded
locks (in-process ``threading.Lock`` plus POSIX ``fcntl.flock`` outside the
cache directory so ``FileBasedCache._cull()`` never touches lockfiles) and
always write explicit timeouts.
"""

from __future__ import annotations

import hashlib
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from django.core.cache import cache

_fcntl: Any
try:
    import fcntl as _fcntl
except ImportError:  # Windows dev/test environment
    _fcntl = None

_LOCK_SHARDS = 64
_THREAD_LOCKS = tuple(threading.Lock() for _ in range(_LOCK_SHARDS))
_LOCK_DIR = Path(tempfile.gettempdir()) / "codechronicle-cache-locks"


def _shard_for(key: str) -> int:
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=2).digest()
    return int.from_bytes(digest, "big") % _LOCK_SHARDS


@contextmanager
def cache_key_lock(key: str) -> Iterator[None]:
    """Serialize threads and (on POSIX) processes operating on ``key``."""
    shard = _shard_for(key)
    with _THREAD_LOCKS[shard]:
        if _fcntl is None:
            yield
            return
        _LOCK_DIR.mkdir(parents=True, exist_ok=True)
        lock_path = _LOCK_DIR / f"shard-{shard:02d}.lock"
        with lock_path.open("a+") as lock_file:
            _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_EX)
            try:
                yield
            finally:
                _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_UN)


def cache_add_atomic(key: str, value: Any, timeout: int | float) -> bool:
    """Atomically set ``key`` only if absent, safe across ``FileBasedCache`` workers."""
    with cache_key_lock(key):
        return bool(cache.add(key, value, timeout=timeout))


def cache_increment_with_ttl(key: str, timeout: int | float, delta: int = 1) -> int:
    """Atomically increment an integer key while preserving ``timeout`` seconds."""
    with cache_key_lock(key):
        new_value = int(cache.get(key, 0)) + delta
        cache.set(key, new_value, timeout)
        return new_value


def cache_delete_if_equal(key: str, expected: Any) -> bool:
    """Atomically delete ``key`` only when its current value equals ``expected``."""
    with cache_key_lock(key):
        if cache.get(key) == expected:
            cache.delete(key)
            return True
        return False


def cache_refresh_if_equal(key: str, expected: Any, timeout: int | float) -> bool:
    """Atomically update ``key``'s TTL only when its current value equals ``expected``."""
    with cache_key_lock(key):
        if cache.get(key) == expected:
            cache.set(key, expected, timeout)
            return True
        return False
