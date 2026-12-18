"""
GCB Argus — authentication primitives.

Responsibilities:
  * password hashing / verification (werkzeug)
  * login throttling (username + IP, in-process)
  * session issue / expire / touch
  * CSRF token generation and comparison
  * demo-user bootstrap (called by seed_demo.py)

Authorization decorators live in app.py because they need Flask's `g`.
"""
import hmac
import secrets
import threading
from datetime import datetime, timedelta

from flask import session, request
from werkzeug.security import generate_password_hash, check_password_hash

from config import (
    LOGIN_MAX_FAILS, LOCKOUT_MINUTES, IDLE_MINUTES,
    utc_now, utc_now_iso,
)


# ---------------------------------------------------------------------------
# demo users
# ---------------------------------------------------------------------------
DEMO_PASSWORD = "Argus#Demo2026"

# (username, display name, role, branch_code)
DEMO_USERS = [
    ("analyst1",        "Ama Analyst",     "analyst",        None),
    ("analyst2",        "Kofi Analyst",    "analyst",        None),
    ("supervisor1",     "Esi Supervisor",  "supervisor",     None),
    ("auditor1",        "Yaw Auditor",     "auditor",        None),
    ("officer.nkawkaw", "Kwabena Officer", "branch_officer", "206"),
    ("manager.nkawkaw", "Akua Manager",    "branch_manager", "206"),
    ("officer.koforidua","Yaa Officer",    "branch_officer", "201"),
]

ROLE_PERMS = {
    "analyst":         {"trace", "retrace", "request_freeze", "escalate",
                        "view", "report"},
    "supervisor":      {"trace", "retrace", "view", "report",
                        "approve_freeze", "reject_freeze", "lift_hold",
                        "close_case",
                        "view_audit_log"},
    "auditor":         {"view", "report",
                        "view_audit_log", "export_audit_log"},
    "branch_officer":  {"submit_branch_report", "view_branch_reports"},
    "branch_manager":  {"submit_branch_report", "view_branch_reports"},
}


def can(user, perm):
    """user is a dict with a 'role' key; perm is a string."""
    if not user:
        return False
    return perm in ROLE_PERMS.get(user["role"], set())


# ---------------------------------------------------------------------------
# password hashing
# ---------------------------------------------------------------------------
def hash_password(pw: str) -> str:
    return generate_password_hash(pw, method="pbkdf2:sha256")


def verify_password(pw_hash: str, pw: str) -> bool:
    return check_password_hash(pw_hash, pw)


def ensure_demo_users(conn):
    """Idempotent: create or update every demo account."""
    for username, name, role, branch_code in DEMO_USERS:
        row = conn.execute("SELECT username FROM users WHERE username=?",
                           (username,)).fetchone()
        if not row:
            conn.execute(
                "INSERT INTO users (username, name, role, branch_code, password_hash)"
                " VALUES (?,?,?,?,?)",
                (username, name, role, branch_code,
                 hash_password(DEMO_PASSWORD)),
            )
    conn.commit()


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------
def new_csrf() -> str:
    return secrets.token_urlsafe(32)


def check_csrf() -> bool:
    tok = request.headers.get("X-CSRF-Token", "")
    sess = session.get("csrf", "")
    if not tok or not sess:
        return False
    return hmac.compare_digest(tok, sess)


# ---------------------------------------------------------------------------
# session lifecycle
# ---------------------------------------------------------------------------
def issue_session(user: dict, csrf: str) -> None:
    session.clear()
    session["username"] = user["username"]
    session["name"] = user["name"]
    session["role"] = user["role"]
    session["branch_code"] = user.get("branch_code")
    session["branch_name"] = user.get("branch_name")
    session["csrf"] = csrf
    session["last_seen"] = utc_now().isoformat()


def clear_session() -> None:
    session.clear()


def session_expired() -> bool:
    ls = session.get("last_seen")
    if not ls:
        return True
    try:
        last = datetime.fromisoformat(ls)
    except ValueError:
        return True
    return (utc_now() - last) > timedelta(minutes=IDLE_MINUTES)


def touch_session() -> None:
    session["last_seen"] = utc_now().isoformat()


def current_user():
    """Return the logged-in user dict, or None. Expires idle sessions."""
    if not session.get("username"):
        return None
    if session_expired():
        clear_session()
        return None
    touch_session()
    user = {
        "username": session["username"],
        "name": session["name"],
        "role": session["role"],
    }
    bc = session.get("branch_code")
    if bc:
        user["branch_code"] = bc
        bn = session.get("branch_name")
        if bn:
            user["branch_name"] = bn
    return user


# ---------------------------------------------------------------------------
# login throttling — in-process, keyed on (username, ip)
# ---------------------------------------------------------------------------
_fails = {}
_fails_lock = threading.Lock()


def is_locked(username: str, ip: str) -> bool:
    with _fails_lock:
        count, lock_until = _fails.get((username, ip), (0, None))
        if lock_until and utc_now() < lock_until:
            return True
        if lock_until and utc_now() >= lock_until:
            _fails.pop((username, ip), None)
        return False


def record_login_attempt(username: str, ip: str, success: bool) -> None:
    key = (username, ip)
    with _fails_lock:
        if success:
            _fails.pop(key, None)
            return
        count, _ = _fails.get(key, (0, None))
        count += 1
        lock_until = None
        if count >= LOGIN_MAX_FAILS:
            lock_until = utc_now() + timedelta(minutes=LOCKOUT_MINUTES)
        _fails[key] = (count, lock_until)


def reset_throttle():
    """Test helper — clears all throttle state."""
    with _fails_lock:
        _fails.clear()
