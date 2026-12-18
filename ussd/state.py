"""
Per-session state machine. In-process, thread-safe, TTL-bounded.

Each entry is a dict produced by handler._new_session(); this module only owns
storage, expiry and eviction. The handler is free to mutate the dict it reads.

Sessions expire after USSD_SESSION_TTL_SECONDS since their last activity. A
request that arrives after expiry sees no session and is treated as a fresh
dial (which, for a chain longer than one segment, means the handler rejects it
as tampering — the correct behaviour when state is gone).
"""
import threading
import time
from collections import OrderedDict

from config import USSD_SESSION_TTL_SECONDS

# Hard cap on concurrent sessions. Prevents an accidental memory blow-up if a
# bot floods /ussd/callback with unique sessionIds.
_MAX_SESSIONS = 4096

_lock = threading.Lock()
_sessions = OrderedDict()   # session_id -> state dict


def _now():
    return time.monotonic()


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def get(session_id):
    """Return the session dict, or None if missing/expired. Does not refresh
    the last_seen timestamp — the caller must call put() to do that."""
    if not session_id:
        return None
    with _lock:
        s = _sessions.get(session_id)
        if s is None:
            return None
        if _now() - s["last_seen"] > USSD_SESSION_TTL_SECONDS:
            _sessions.pop(session_id, None)
            return None
        return s


def put(session_id, state):
    """Insert or refresh a session. Updates last_seen and evicts the oldest
    session if we exceed the cap."""
    if not session_id:
        return
    with _lock:
        state["last_seen"] = _now()
        _sessions[session_id] = state
        _sessions.move_to_end(session_id)
        while len(_sessions) > _MAX_SESSIONS:
            _sessions.popitem(last=False)


def drop(session_id):
    """Forget a session immediately (used on tamper detection and after END)."""
    if not session_id:
        return
    with _lock:
        _sessions.pop(session_id, None)


def reset_all():
    """Test helper — wipes every session."""
    with _lock:
        _sessions.clear()


def count():
    """Test helper / introspection. Does not include expired entries."""
    with _lock:
        now = _now()
        live = [s for s in _sessions.values()
                if now - s["last_seen"] <= USSD_SESSION_TTL_SECONDS]
        return len(live)
