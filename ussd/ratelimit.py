"""
Sliding-window rate limiter for the USSD channel.

Two independent buckets are used by the handler:
    ratelimit.allow(f"ph:{phone}")   # per phone number
    ratelimit.allow(f"ip:{ip}")      # per source IP

Each bucket allows USSD_RATE_LIMIT_PER_MIN requests in any rolling 60-second
window. Anything above that is refused by the caller (the handler returns
"END Too many requests. Try again later.").

In-process and thread-safe. Fine for a single-process Flask dev server; a
real deployment would move this to Redis or the gateway's own limiter.
"""
import threading
import time
from collections import defaultdict, deque

from config import USSD_RATE_LIMIT_PER_MIN

# How long a bucket is retained after its newest hit. If we haven't seen a key
# for a while, we don't want to keep its deque forever.
_IDLE_EVICT_SECONDS = 600  # 10 minutes

# Hard cap on distinct keys we track. Prevents an adversary from allocating
# unbounded memory by hitting us from many phone/IP values.
_MAX_KEYS = 8192

_lock = threading.Lock()
_hits = defaultdict(deque)   # key -> deque[monotonic timestamps]
_last_touched = {}           # key -> monotonic time of last allow() call


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def allow(key: str) -> bool:
    """
    Record a hit against `key` and return True if it is under the limit.
    Returns False when the rolling window is already full.
    """
    if not key:
        return True   # never block on a missing key
    now = time.monotonic()
    with _lock:
        _maybe_evict_idle(now)
        q = _hits.get(key)
        if q is None:
            q = deque()
            _hits[key] = q
        # drop timestamps older than 60s
        cutoff = now - 60
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= USSD_RATE_LIMIT_PER_MIN:
            _last_touched[key] = now
            return False
        q.append(now)
        _last_touched[key] = now
        _enforce_key_cap(now)
        return True


def reset_all() -> None:
    """Test helper — clears every bucket."""
    with _lock:
        _hits.clear()
        _last_touched.clear()


def count_for(key: str) -> int:
    """Diagnostic: how many hits are currently inside the window for `key`."""
    with _lock:
        q = _hits.get(key)
        if not q:
            return 0
        cutoff = time.monotonic() - 60
        while q and q[0] < cutoff:
            q.popleft()
        return len(q)


# ---------------------------------------------------------------------------
# internal
# ---------------------------------------------------------------------------
def _maybe_evict_idle(now: float) -> None:
    """Drop keys not touched recently so the dict doesn't grow unbounded."""
    if not _last_touched:
        return
    stale = [k for k, t in _last_touched.items() if now - t > _IDLE_EVICT_SECONDS]
    for k in stale:
        _last_touched.pop(k, None)
        _hits.pop(k, None)


def _enforce_key_cap(now: float) -> None:
    """If we're over the key cap, drop the oldest untouched keys."""
    if len(_hits) <= _MAX_KEYS:
        return
    # order by last_touched ascending — cheapest to iterate is fine here
    ordered = sorted(_last_touched.items(), key=lambda kv: kv[1])
    overflow = len(_hits) - _MAX_KEYS
    for k, _ in ordered[:overflow]:
        _last_touched.pop(k, None)
        _hits.pop(k, None)
