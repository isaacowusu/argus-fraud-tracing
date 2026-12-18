"""
GCB Argus — Flask app. Server-side authorization, CSRF, throttling, audit.
"""
import csv
import io
import json, os, re, secrets, sys, threading
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlparse

from flask import (Flask, Response, render_template, request, jsonify, session,
                   redirect, url_for, g)

import db
import auth
from auth import (current_user, can, check_csrf, new_csrf, issue_session,
                  clear_session, ROLE_PERMS)
from config import (
    argus_now, IDLE_MINUTES, USSD_SESSION_TTL_SECONDS,
    BRANCH_MAX_CHECKS_PER_HOUR, BRANCH_MAX_REPORTS_PER_HOUR,
    utc_now, utc_now_iso,
)
from constants import parse_account, format_account, branch_name, mask_account
from matching import normalize_amount_check
import trace_engine
import intake
from names import compare_names
from notify import notify, notify_role

import ussd.handler as ussd_handler


# ---------------------------------------------------------------------------
# app setup
# ---------------------------------------------------------------------------
DEMO_MODE = os.environ.get("ARGUS_DEMO_MODE", "1") == "1"
HTTPS = os.environ.get("ARGUS_HTTPS", "0") == "1"
DEBUG = os.environ.get("ARGUS_DEBUG", "0") == "1"
HOST = os.environ.get("ARGUS_HOST", "127.0.0.1")
USSD_SIM_ENABLED = int(os.environ.get("ARGUS_USSD_SIM_ENABLED", DEMO_MODE)) == 1
USSD_DEBUG_ENABLED = os.environ.get("ARGUS_USSD_DEBUG", "0") == "1"

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=HTTPS,
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=IDLE_MINUTES),
)
if "SECRET_KEY" not in os.environ:
    print("WARNING: SECRET_KEY not set — using an ephemeral key.", file=sys.stderr)

app.register_blueprint(ussd_handler.bp)

import generate_mock_data

db.init_db()
generate_mock_data.write()

if DEMO_MODE:
    _c = db.connect()
    _wiped = []
    for _t in ("cases", "holds", "blacklist_registry", "audit_log", "notifications"):
        try:
            _c.execute(f"DELETE FROM {_t}")
            _wiped.append(_t)
        except Exception as _e:
            print(f"DEMO wipe skipped {_t}: {_e}", file=sys.stderr)
    _c.commit()
    _c.close()
    print(f"DEMO_MODE: cleared {', '.join(_wiped) or 'nothing'}", file=sys.stderr)


# ---------------------------------------------------------------------------
# masking helpers
# ---------------------------------------------------------------------------
ACCOUNT_RE = re.compile(r"\b(\d{9})(\d{4})\b")
GHA_RE = re.compile(r"GHA-(\d{9})-(\d)")


def mask_detail(text):
    if not text:
        return text
    text = ACCOUNT_RE.sub(lambda m: "*" * 9 + m.group(2), text)
    text = GHA_RE.sub(
        lambda m: "GHA-*****" + m.group(1)[-4:] + "-" + m.group(2), text
    )
    return text


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


# ---------------------------------------------------------------------------
# decorators
# ---------------------------------------------------------------------------
def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        user = current_user()
        if user is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "unauthorized"}), 401
            return redirect(url_for("login_page"))
        g.user = user
        return fn(*a, **kw)
    return wrapper


def requires(perm):
    def deco(fn):
        @wraps(fn)
        @login_required
        def wrapper(*a, **kw):
            if not can(g.user, perm):
                return jsonify({"error": "forbidden"}), 403
            return fn(*a, **kw)
        return wrapper
    return deco


def csrf_protect(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not check_csrf():
            return jsonify({"error": "csrf"}), 403
        return fn(*a, **kw)
    return wrapper


# ---------------------------------------------------------------------------
# pages
# ---------------------------------------------------------------------------
@app.route("/login")
def login_page():
    if current_user():
        return redirect(url_for("index"))
    return render_template("login.html", demo_mode=DEMO_MODE, users=auth.DEMO_USERS)


@app.route("/")
@login_required
def index():
    return render_template("index.html", user=g.user, demo_mode=DEMO_MODE)


@app.route("/account-opening")
@login_required
def account_opening_portal():
    return render_template("account_opening.html", csrf_token=session.get("csrf"))


# ---------------------------------------------------------------------------
# auth API
# ---------------------------------------------------------------------------
@app.route("/api/auth/login", methods=["POST"])
def api_login():
    data = request.get_json() or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    ip = request.remote_addr or "0.0.0.0"

    if auth.is_locked(username, ip):
        return jsonify({"error": "Too many attempts. Try again later."}), 429

    conn = db.connect()
    row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    ok = bool(row) and auth.verify_password(row["password_hash"], password)
    if not ok:
        auth.record_login_attempt(username, ip, success=False)
        db.audit(conn, username, None, "login_failed", detail=f"ip={ip}")
        conn.commit(); conn.close()
        return jsonify({"error": "Invalid username or password."}), 401

    auth.record_login_attempt(username, ip, success=True)
    user = {"username": row["username"], "name": row["name"], "role": row["role"]}
    branch_code = row["branch_code"] if "branch_code" in row.keys() else None
    if branch_code:
        from constants import BRANCH_CODES
        user["branch_code"] = branch_code
        user["branch_name"] = BRANCH_CODES.get(branch_code, branch_code)
    csrf = new_csrf()
    issue_session(user, csrf)
    db.audit(conn, username, user["role"], "login", detail=f"ip={ip}")
    conn.commit(); conn.close()
    return jsonify({"user": user, "csrf_token": csrf})


@app.route("/api/auth/logout", methods=["POST"])
@login_required
@csrf_protect
def api_logout():
    conn = db.connect()
    db.audit(conn, g.user["username"], g.user["role"], "logout")
    conn.commit(); conn.close()
    clear_session()
    return jsonify({"ok": True})


@app.route("/api/auth/me")
@login_required
def api_me():
    return jsonify({"user": g.user, "csrf_token": session.get("csrf")})


@app.route("/api/meta/lookups")
@login_required
def api_meta_lookups():
    from constants import BRANCH_CODES, CLASS_CODES
    return jsonify({
        "branches": [
            {"code": code, "name": name}
            for code, name in sorted(BRANCH_CODES.items())
        ],
        "classes": [
            {"code": code, "name": info["name"], "type": info["type"]}
            for code, info in sorted(CLASS_CODES.items())
        ],
    })


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------
@app.route("/api/notifications")
@login_required
def api_notifications():
    since = (request.args.get("since") or "").strip()
    limit = min(int(request.args.get("limit", 30)), 100)
    uname = g.user["username"]
    role = g.user["role"]

    conn = db.connect()
    where = ["(recipient_username = ? OR recipient_role = ?)"]
    params = [uname, role]
    if since:
        where.append("created_at > ?")
        params.append(since)

    rows = conn.execute(
        "SELECT id, created_at, kind, case_id, message, read_at "
        "FROM notifications WHERE " + " AND ".join(where) +
        " ORDER BY created_at DESC LIMIT ?",
        params + [limit],
    ).fetchall()

    unread = conn.execute(
        "SELECT COUNT(*) c FROM notifications "
        "WHERE (recipient_username = ? OR recipient_role = ?) "
        "AND read_at IS NULL",
        (uname, role),
    ).fetchone()["c"]
    conn.close()

    items = [{
        "id": r["id"],
        "created_at": r["created_at"],
        "kind": r["kind"],
        "case_id": r["case_id"],
        "message": r["message"],
        "read": r["read_at"] is not None,
    } for r in rows]
    return jsonify({"items": items, "unread_count": unread})


@app.route("/api/notifications/read", methods=["POST"])
@login_required
@csrf_protect
def api_notifications_read():
    data = request.get_json() or {}
    ids = data.get("ids") or []
    mark_all = bool(data.get("all"))

    uname = g.user["username"]
    role = g.user["role"]
    now = utc_now_iso()

    conn = db.connect()
    if mark_all:
        conn.execute(
            "UPDATE notifications SET read_at = ? "
            "WHERE (recipient_username = ? OR recipient_role = ?) "
            "AND read_at IS NULL",
            (now, uname, role),
        )
    elif ids:
        placeholders = ",".join("?" for _ in ids)
        conn.execute(
            f"UPDATE notifications SET read_at = ? WHERE id IN ({placeholders}) "
            f"AND (recipient_username = ? OR recipient_role = ?)",
            (now, *ids, uname, role),
        )
    conn.commit(); conn.close()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# case object post-processing
# ---------------------------------------------------------------------------
def _holds_for_case(conn, case_id):
    rows = conn.execute("SELECT * FROM holds WHERE case_id=?", (case_id,)).fetchall()
    return [dict(r) for r in rows]


def _decorate_case(case, user, conn):
    v = case.get("victim") or {}
    if v.get("account_id"):
        v["display_number"] = v["account_id"]
    for n in case.get("nodes", []) or []:
        if n.get("account_id"):
            n["display_number"] = n["account_id"]

    holds = {h["account_id"]: h for h in _holds_for_case(conn, case["case_id"])}
    secured = 0.0
    pending_any = False
    for n in case["nodes"]:
        h = holds.get(n["account_id"])
        if h:
            n["freeze_status"] = h["status"]
            n["freeze"] = {
                "hold_amount": h["hold_amount"], "type": h["type"],
                "requested_by": h["requested_by"], "requested_at": h["requested_at"],
                "decided_by": h["approved_by"] or h["lifted_by"],
                "decided_at": h["approved_at"] or h["lifted_at"],
                "reason": h["reason"] or h["lift_reason"],
            }
            if h["status"] == "frozen":
                secured += h["hold_amount"]
            if h["status"] in ("requested", "escalated"):
                pending_any = True
        else:
            n["freeze_status"] = "none"
            n["freeze"] = None

        actions = []
        role = user["role"]
        if role == "analyst":
            if h is None and n["estimated_held"] > 0 and n["risk_level"] != "VICTIM" \
                    and not n["is_boundary"]:
                if n["legitimate_business"]:
                    actions.append("escalate")
                else:
                    actions.append("request_freeze")
            elif h and h["status"] == "rejected":
                if n["legitimate_business"]:
                    actions.append("escalate")
                else:
                    actions.append("request_freeze")
        elif role == "supervisor":
            if h and h["status"] in ("requested", "escalated"):
                actions += ["approve", "reject"]
            if h and h["status"] == "frozen":
                actions.append("lift_hold")
        n["allowed_actions"] = actions

    case["summary"]["secured_amount"] = round(secured, 2)
    case["permissions"] = {
        "can_retrace": (user["role"] in ("analyst", "supervisor")
                        and not pending_any
                        and not any(h["status"] == "frozen"
                                    for h in holds.values())),
        "can_close": (user["role"] == "supervisor"
                      and not pending_any
                      and case["status"] in ("Open", "Needs triage")),
    }
    return case


# ---------------------------------------------------------------------------
# trace / retrace
# ---------------------------------------------------------------------------
@app.route("/api/trace", methods=["POST"])
@requires("trace")
@csrf_protect
def api_trace():
    data = request.get_json() or {}
    conn = db.connect()
    try:
        try:
            case = intake.create_case_from_report(
                conn,
                source="staff",
                victim_account=data.get("victim_account", ""),
                reported_amount=data.get("reported_amount"),
                amount_unknown=bool(data.get("amount_unknown")),
                disputed_tx_ids=data.get("disputed_tx_ids"),
                opened_by=g.user["username"],
                opened_by_role=g.user["role"],
            )
        except intake.DuplicateCase as d:
            return jsonify({"error": "case already exists", "case_id": d.case_id}), 409
        except intake.IntakeError as e:
            return jsonify({"error": e.message}), e.http_status

        # Guard: a non-triage case with no nodes is a bug, not a valid result
        if (not case.get("nodes")) and case.get("status") != "Needs triage":
            conn.rollback()
            return jsonify({"error": "No traceable transfers found"}), 422

        db.audit(
            conn, g.user["username"], g.user["role"], "trace",
            case_id=case["case_id"], account_id=case["victim"]["account_id"],
            detail=(f"reported={case.get('reported_amount')} "
                    f"amount_check={(case.get('amount_check') or {}).get('status')}"),
        )
        conn.commit()
        case = _decorate_case(case, g.user, conn)
        return jsonify(case), 201
    finally:
        try:
            conn.close()
        except Exception:
            pass


@app.route("/api/cases/<case_id>/retrace", methods=["POST"])
@requires("retrace")
@csrf_protect
def api_retrace(case_id):
    data = request.get_json() or {}
    chosen = data.get("disputed_tx_ids") or []

    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close()
        return jsonify({"error": "case not found"}), 404
    if conn.execute("SELECT 1 FROM holds WHERE case_id=? LIMIT 1", (case_id,)).fetchone():
        conn.close()
        return jsonify({"error": "Cannot retrace while a freeze request exists."}), 409

    needs_triage = (case.get("status") == "Needs triage"
                    or case.get("needs_triage") is True)
    if needs_triage and not chosen:
        conn.close()
        return jsonify({"error": "disputed_tx_ids is required for a needs-triage case"}), 422

    amount = case.get("reported_amount")

    try:
        new_case = intake.create_case_from_report(
            conn,
            source=case.get("source", "staff"),
            victim_account=case["victim"]["account_id"],
            reported_amount=amount,
            amount_unknown=(amount is None),
            disputed_tx_ids=chosen or case.get("disputed_tx_ids"),
            opened_by=g.user["username"],
            opened_by_role=g.user["role"],
            force=True,
        )
    except intake.IntakeError as e:
        conn.close()
        return jsonify({"error": e.message}), e.http_status

    case["nodes"] = new_case["nodes"]
    case["edges"] = new_case["edges"]
    case["candidate_transfers"] = new_case["candidate_transfers"]
    case["disputed_tx_ids"] = new_case["disputed_tx_ids"]
    case["summary"] = new_case["summary"]
    case["as_of"] = new_case["as_of"]
    case["amount_check"] = new_case["amount_check"]
    case["status"] = "Open"
    case["needs_triage"] = False
    case["timeline"].append({
        "ts": argus_now().replace(microsecond=0).isoformat(),
        "event": "Triage completed" if needs_triage else "Case re-traced",
        "by": g.user["username"], "role": g.user["role"],
    })

    conn.execute("DELETE FROM cases WHERE case_id=?", (new_case["case_id"],))

    db.save_case(conn, case)
    db.audit(conn, g.user["username"], g.user["role"], "retrace", case_id=case_id)
    conn.commit()
    case = _decorate_case(case, g.user, conn)
    conn.close()
    return jsonify(case)


# ---------------------------------------------------------------------------
# case listing / detail
# ---------------------------------------------------------------------------
def _case_summary(case):
    br = case.get("branch_report") or {}
    return {
        "case_id": case["case_id"],
        "status": case["status"],
        "opened_at": case["opened_at"],
        "closed_at": case.get("closed_at"),
        "outcome": case.get("outcome"),
        "victim_name": case["victim"]["name"],
        "victim_display": case["victim"]["account_id"],
        "branch_name": case["victim"]["branch_name"],
        "disputed_amount": case["summary"]["disputed_amount"],
        "held_in_gcb": case["summary"]["held_in_gcb"],
        "secured_amount": case["summary"].get("secured_amount", 0.0),
        "seeded": case.get("seeded", False),
        "source": case.get("source", "staff"),
        "needs_triage": case.get("status") == "Needs triage",
        "reported_amount": case.get("reported_amount"),
        "amount_check": normalize_amount_check(case.get("amount_check")),
        "reporter_phone_masked": case.get("reporter_phone_masked"),
        "reporting_branch_name": br.get("reporting_branch_name"),
        "submitted_by": br.get("submitted_by_name") or br.get("submitted_by"),
    }


@app.route("/api/cases")
@requires("view")
def api_cases():
    status = request.args.get("status", "all")
    q = (request.args.get("q") or "").strip().lower()
    limit = min(int(request.args.get("limit", 20)), 100)
    offset = int(request.args.get("offset", 0))
    since = request.args.get("since")
    source = request.args.get("source")

    conn = db.connect()
    sql = "SELECT payload_json FROM cases"
    params = []
    where = []
    if status == "open":
        where.append("status IN ('Open','Needs triage')")
    elif status == "closed":
        where.append("status='Closed'")
    if source and source != "all":
        where.append("source=?")
        params.append(source)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY opened_at DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    items = [json.loads(r["payload_json"]) for r in rows]
    if q:
        digits = q.replace(" ", "").replace("-", "")
        items = [
            c for c in items
            if q in c["case_id"].lower()
            or q in c["victim"]["name"].lower()
            or q in c["victim"]["account_id"]
            or (digits and digits in c["victim"]["account_id"])
        ]
    if since:
        items = [c for c in items if c["opened_at"] > since]
    total = len(items)
    items = items[offset:offset + limit]
    return jsonify({"items": [_case_summary(c) for c in items], "total": total})


@app.route("/api/cases/<case_id>")
@requires("view")
def api_case(case_id):
    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close()
        return jsonify({"error": "case not found"}), 404
    case = _decorate_case(case, g.user, conn)
    conn.close()
    return jsonify(case)


@app.route("/api/cases/new")
@requires("view")
def api_cases_new():
    after = (request.args.get("after") or "").strip()

    conn = db.connect()
    rows = conn.execute(
        "SELECT case_id, payload_json FROM cases "
        "WHERE seeded=0 AND source IN ('ussd','branch') "
        "ORDER BY opened_at DESC LIMIT 200"
    ).fetchall()
    conn.close()

    def _num(cid):
        try:
            return int(cid.split("-")[1])
        except (IndexError, ValueError):
            return 0

    items = []
    highest = 0
    after_n = _num(after) if after else 0

    for r in rows:
        p = json.loads(r["payload_json"])
        n = _num(r["case_id"])
        highest = max(highest, n)
        if after and n > after_n:
            ac = normalize_amount_check(p.get("amount_check")) or {}
            br = p.get("branch_report") or {}
            items.append({
                "case_id": r["case_id"],
                "source": p.get("source", "staff"),
                "opened_at": p.get("opened_at"),
                "victim_name": (p.get("victim") or {}).get("name"),
                "reported_amount": p.get("reported_amount"),
                "amount_check_status": ac.get("status"),
                "reporting_branch_name": br.get("reporting_branch_name"),
            })

    items.sort(key=lambda x: _num(x["case_id"]))
    if not after:
        return jsonify({"items": [], "latest": None})
    return jsonify({"items": items,
                    "latest": f"CASE-{highest:04d}" if highest else None})


# ---------------------------------------------------------------------------
# case timeline
# ---------------------------------------------------------------------------
@app.route("/api/cases/<case_id>/timeline")
@requires("view")
def api_case_timeline(case_id):
    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close()
        return jsonify({"error": "case not found"}), 404

    role = g.user["role"]
    if role in ("branch_officer", "branch_manager"):
        br = g.user.get("branch_code")
        br_report = (case.get("branch_report") or {}).get("reporting_branch_code")
        if not br or br != br_report:
            conn.close()
            return jsonify({"error": "forbidden"}), 403

    rows = conn.execute(
        "SELECT id, ts, username, role, action, account_id, detail "
        "FROM audit_log WHERE case_id=? ORDER BY id ASC",
        (case_id,),
    ).fetchall()
    conn.close()

    items = []
    for r in rows:
        items.append({
            "id": r["id"],
            "ts": r["ts"],
            "username": r["username"],
            "role": r["role"],
            "action": r["action"],
            "account_id": mask_detail(r["account_id"] or ""),
            "detail": mask_detail(r["detail"] or ""),
        })
    return jsonify({"items": items})


# ---------------------------------------------------------------------------
# freeze workflow
# ---------------------------------------------------------------------------
def _find_node(case, account_id):
    for n in case["nodes"]:
        if n["account_id"] == account_id:
            return n
    return None


def _log(case, event, user):
    case["timeline"].append({
        "ts": argus_now().replace(microsecond=0).isoformat(),
        "event": event, "by": user["username"], "role": user["role"],
    })


@app.route("/api/cases/<case_id>/freeze-request", methods=["POST"])
@requires("request_freeze")
@csrf_protect
def api_freeze_request(case_id):
    data = request.get_json() or {}
    account_id = data.get("account_id")
    hold_amount = data.get("hold_amount")
    note = data.get("note")

    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close(); return jsonify({"error": "case not found"}), 404
    node = _find_node(case, account_id)
    if not node:
        conn.close(); return jsonify({"error": "account not in case"}), 404
    if node["legitimate_business"]:
        conn.close(); return jsonify({"error": "Use escalation"}), 403
    if node["risk_level"] in ("VICTIM", "BOUNDARY"):
        conn.close(); return jsonify({"error": "cannot freeze this node"}), 422

    try:
        hold_amount = float(hold_amount)
    except (TypeError, ValueError):
        conn.close(); return jsonify({"error": "hold_amount must be a number"}), 422
    if hold_amount <= 0:
        conn.close(); return jsonify({"error": "hold_amount must be > 0"}), 422
    if hold_amount > node["estimated_held"] + 1e-6:
        conn.close(); return jsonify(
            {"error": f"hold_amount cannot exceed estimated_held ({node['estimated_held']})"}
        ), 422

    now = argus_now().replace(microsecond=0).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO holds "
        "(account_id, case_id, hold_amount, type, status, requested_by,"
        " requested_at, reason) VALUES (?,?,?,?,?,?,?,?)",
        (account_id, case_id, hold_amount, "freeze", "requested",
         g.user["username"], now, note)
    )
    _log(case, f"Freeze requested for {account_id} (GHS {hold_amount:,.2f})", g.user)
    db.save_case(conn, case)
    db.audit(conn, g.user["username"], g.user["role"], "freeze_request",
             case_id=case_id, account_id=account_id,
             detail=f"amount={hold_amount}")

    notify_role(
        conn, "supervisor",
        actor_username=g.user["username"], actor_role=g.user["role"],
        kind="freeze_request", case_id=case_id, account_id=account_id,
        message=f"New freeze request on {case_id} from {g.user['username']}"
    )

    conn.commit()
    case = _decorate_case(case, g.user, conn)
    conn.close()
    return jsonify(case)


@app.route("/api/cases/<case_id>/escalate", methods=["POST"])
@requires("escalate")
@csrf_protect
def api_escalate(case_id):
    data = request.get_json() or {}
    account_id = data.get("account_id")
    justification = (data.get("justification") or "").strip()
    if len(justification) < 20:
        return jsonify({"error": "justification must be at least 20 characters"}), 422

    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close(); return jsonify({"error": "case not found"}), 404
    node = _find_node(case, account_id)
    if not node:
        conn.close(); return jsonify({"error": "account not in case"}), 404

    now = argus_now().replace(microsecond=0).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO holds "
        "(account_id, case_id, hold_amount, type, status, requested_by,"
        " requested_at, reason) VALUES (?,?,?,?,?,?,?,?)",
        (account_id, case_id, node["estimated_held"], "escalation", "escalated",
         g.user["username"], now, justification)
    )
    _log(case, f"Escalation raised for {account_id}", g.user)
    db.save_case(conn, case)
    db.audit(conn, g.user["username"], g.user["role"], "escalate",
             case_id=case_id, account_id=account_id, detail=justification)

    notify_role(
        conn, "supervisor",
        actor_username=g.user["username"], actor_role=g.user["role"],
        kind="escalation", case_id=case_id, account_id=account_id,
        message=f"New escalation on {case_id} from {g.user['username']}"
    )

    conn.commit()
    case = _decorate_case(case, g.user, conn)
    conn.close()
    return jsonify(case)


@app.route("/api/cases/<case_id>/freeze-decision", methods=["POST"])
@requires("approve_freeze")
@csrf_protect
def api_freeze_decision(case_id):
    data = request.get_json() or {}
    account_id = data.get("account_id")
    decision = data.get("decision")
    reason = (data.get("reason") or "").strip()
    if decision not in ("approve", "reject"):
        return jsonify({"error": "decision must be approve or reject"}), 422
    if decision == "reject" and not reason:
        return jsonify({"error": "reject requires a reason"}), 422

    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close(); return jsonify({"error": "case not found"}), 404
    h = conn.execute("SELECT * FROM holds WHERE case_id=? AND account_id=?",
                     (case_id, account_id)).fetchone()
    if not h:
        conn.close(); return jsonify({"error": "no request for that account"}), 404
    if h["status"] not in ("requested", "escalated"):
        conn.close(); return jsonify({"error": "nothing to decide"}), 409
    if h["requested_by"] == g.user["username"]:
        conn.close(); return jsonify(
            {"error": "The person deciding must differ from the requester."}), 403
    if h["type"] == "escalation" and not reason and decision == "approve":
        conn.close(); return jsonify({"error": "approval of escalation requires a reason"}), 422

    now = argus_now().replace(microsecond=0).isoformat()
    new_status = "frozen" if decision == "approve" else "rejected"
    conn.execute(
        "UPDATE holds SET status=?, approved_by=?, approved_at=?, reason=?"
        " WHERE account_id=? AND case_id=?",
        (new_status, g.user["username"], now, reason or h["reason"],
         account_id, case_id)
    )
    _log(case, f"Freeze {'approved' if decision=='approve' else 'rejected'}"
               f" for {account_id}", g.user)
    db.save_case(conn, case)
    db.audit(conn, g.user["username"], g.user["role"],
             f"freeze_{decision}", case_id=case_id, account_id=account_id,
             detail=reason)

    action_text = "approved" if decision == "approve" else "rejected"
    if h["requested_by"]:
        notify(
            conn, recipient_username=h["requested_by"],
            actor_username=g.user["username"], actor_role=g.user["role"],
            kind=f"freeze_{action_text}", case_id=case_id, account_id=account_id,
            message=(f"Freeze {action_text} on {case_id} by {g.user['username']}"
                     + (f": {reason}" if reason else ""))
        )
    notify_role(
        conn, "auditor",
        actor_username=g.user["username"], actor_role=g.user["role"],
        kind=f"freeze_{action_text}", case_id=case_id, account_id=account_id,
        message=f"Freeze {action_text} on {case_id} by {g.user['username']}"
    )

    conn.commit()
    case = _decorate_case(case, g.user, conn)
    conn.close()
    return jsonify(case)


@app.route("/api/cases/<case_id>/lift-hold", methods=["POST"])
@requires("lift_hold")
@csrf_protect
def api_lift_hold(case_id):
    data = request.get_json() or {}
    account_id = data.get("account_id")
    reason = (data.get("reason") or "").strip()
    if not reason:
        return jsonify({"error": "reason required"}), 422

    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close(); return jsonify({"error": "case not found"}), 404
    h = conn.execute("SELECT * FROM holds WHERE case_id=? AND account_id=?",
                     (case_id, account_id)).fetchone()
    if not h or h["status"] != "frozen":
        conn.close(); return jsonify({"error": "no active hold to lift"}), 409

    now = argus_now().replace(microsecond=0).isoformat()
    conn.execute(
        "UPDATE holds SET status='lifted', lifted_by=?, lifted_at=?,"
        " lift_reason=? WHERE account_id=? AND case_id=?",
        (g.user["username"], now, reason, account_id, case_id)
    )
    _log(case, f"Hold lifted on {account_id}: {reason}", g.user)
    db.save_case(conn, case)
    db.audit(conn, g.user["username"], g.user["role"], "lift_hold",
             case_id=case_id, account_id=account_id, detail=reason)

    if h["requested_by"]:
        notify(
            conn, recipient_username=h["requested_by"],
            actor_username=g.user["username"], actor_role=g.user["role"],
            kind="lift_hold", case_id=case_id, account_id=account_id,
            message=f"Hold lifted on {case_id} by {g.user['username']}: {reason}"
        )
    notify_role(
        conn, "auditor",
        actor_username=g.user["username"], actor_role=g.user["role"],
        kind="lift_hold", case_id=case_id, account_id=account_id,
        message=f"Hold lifted on {case_id} by {g.user['username']}"
    )

    conn.commit()
    case = _decorate_case(case, g.user, conn)
    conn.close()
    return jsonify(case)


@app.route("/api/cases/<case_id>/close", methods=["POST"])
@requires("close_case")
@csrf_protect
def api_close_case(case_id):
    data = request.get_json() or {}
    outcome = data.get("outcome")
    note = (data.get("note") or "").strip()
    valid = {"Funds Secured", "Partially Secured", "Unrecovered", "False Alarm"}
    if outcome not in valid:
        return jsonify({"error": f"outcome must be one of {sorted(valid)}"}), 422
    if not note:
        return jsonify({"error": "note required"}), 422

    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close(); return jsonify({"error": "case not found"}), 404
    pending = conn.execute(
        "SELECT 1 FROM holds WHERE case_id=? AND status IN ('requested','escalated')"
        " LIMIT 1", (case_id,)).fetchone()
    if pending:
        conn.close()
        return jsonify({"error": "Cannot close: freeze requests are pending."}), 409

    now = argus_now().replace(microsecond=0).isoformat()
    case["status"] = "Closed"
    case["closed_at"] = now
    case["closed_by"] = g.user["username"]
    case["outcome"] = outcome
    case["close_note"] = note
    _log(case, f"Case closed: {outcome} — {note}", g.user)
    db.save_case(conn, case)
    db.audit(conn, g.user["username"], g.user["role"], "close_case",
             case_id=case_id, detail=f"{outcome}: {note}")

    analysts = set()
    for ev in case.get("timeline", []):
        if ev.get("role") == "analyst" and ev.get("by"):
            analysts.add(ev["by"])
    for a in analysts:
        notify(
            conn, recipient_username=a,
            actor_username=g.user["username"], actor_role=g.user["role"],
            kind="close_case", case_id=case_id,
            message=f"Case {case_id} closed: {outcome}"
        )
    notify_role(
        conn, "auditor",
        actor_username=g.user["username"], actor_role=g.user["role"],
        kind="close_case", case_id=case_id,
        message=f"Case {case_id} closed: {outcome}"
    )

    conn.commit()
    case = _decorate_case(case, g.user, conn)
    conn.close()
    return jsonify(case)


# ---------------------------------------------------------------------------
# reporting / dashboard
# ---------------------------------------------------------------------------
@app.route("/api/cases/<case_id>/report-log", methods=["POST"])
@requires("report")
@csrf_protect
def api_report_log(case_id):
    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close(); return jsonify({"error": "case not found"}), 404
    db.audit(conn, g.user["username"], g.user["role"], "report_generated",
             case_id=case_id)
    conn.commit(); conn.close()
    return "", 204


@app.route("/api/holds")
@requires("view")
def api_holds():
    conn = db.connect()
    rows = conn.execute(
        "SELECT * FROM holds WHERE status='frozen' ORDER BY approved_at DESC").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/approvals")
@requires("view")
def api_approvals():
    conn = db.connect()
    rows = conn.execute(
        "SELECT * FROM holds "
        "WHERE status IN ('requested','escalated') "
        "ORDER BY requested_at ASC"
    ).fetchall()
    out = []
    for h in rows:
        case = db.load_case(conn, h["case_id"])
        if not case:
            continue
        node = next((n for n in case.get("nodes", [])
                     if n["account_id"] == h["account_id"]), None)
        out.append({
            "account_id": h["account_id"],
            "case_id": h["case_id"],
            "hold_amount": h["hold_amount"],
            "type": h["type"],
            "status": h["status"],
            "requested_by": h["requested_by"],
            "requested_at": h["requested_at"],
            "reason": h["reason"],
            "account_name": (node or {}).get("name", h["account_id"]),
            "account_display": (node or {}).get("display_number", h["account_id"]),
            "risk_level": (node or {}).get("risk_level"),
            "estimated_held": (node or {}).get("estimated_held", 0.0),
            "victim_name": case.get("victim", {}).get("name"),
            "victim_display": case.get("victim", {}).get("account_id"),
            "case_status": case.get("status"),
        })
    conn.close()
    return jsonify({"items": out, "total": len(out)})


@app.route("/api/dashboard/summary")
@requires("view")
def api_summary():
    conn = db.connect()
    open_cases = conn.execute(
        "SELECT COUNT(*) c FROM cases WHERE status IN ('Open','Needs triage')"
    ).fetchone()["c"]
    closed_cases = conn.execute(
        "SELECT COUNT(*) c FROM cases WHERE status='Closed'"
    ).fetchone()["c"]
    frozen = conn.execute(
        "SELECT COUNT(*) c FROM holds WHERE status='frozen'"
    ).fetchone()["c"]
    pending = conn.execute(
        "SELECT COUNT(*) c FROM holds WHERE status IN ('requested','escalated')"
    ).fetchone()["c"]
    conn.close()
    return jsonify({
        "open_cases": open_cases, "closed_cases": closed_cases,
        "frozen_accounts": frozen, "pending_approvals": pending,
    })


def _range_days(rng):
    return {"7d": 7, "30d": 30, "90d": 90, "all": None}.get(rng, 30)


@app.route("/api/stats")
@requires("view")
def api_stats():
    rng = request.args.get("range", "30d")
    days = _range_days(rng)
    now = argus_now()
    cutoff = (now - timedelta(days=days)) if days else None

    conn = db.connect()
    rows = conn.execute("SELECT * FROM cases").fetchall()
    conn.close()
    cases = [json.loads(r["payload_json"]) for r in rows]
    if cutoff:
        cases = [c for c in cases if datetime.fromisoformat(c["opened_at"]) >= cutoff]

    total_cases = len(cases)
    total_disputed = sum(c["summary"]["disputed_amount"] for c in cases)
    total_secured = sum(c["summary"].get("secured_amount", 0.0) for c in cases)
    secured_rate = round(total_secured / total_disputed * 100, 1) if total_disputed else 0.0

    ftf = [c["summary"]["minutes_to_first_freeze"]
           for c in cases if c["summary"].get("minutes_to_first_freeze") is not None]
    ftf.sort()
    med_ftf = ftf[len(ftf) // 2] if ftf else None

    suppressed = sum(1 for c in cases for n in c["nodes"]
                     if n.get("legitimate_business") and n.get("rules"))

    weeks = {}
    for c in cases:
        dt = datetime.fromisoformat(c["opened_at"])
        ws = (dt - timedelta(days=dt.weekday())).date().isoformat()
        w = weeks.setdefault(ws, {"week_start": ws, "count": 0, "disputed": 0.0,
                                   "secured": 0.0, "ftf": []})
        w["count"] += 1
        w["disputed"] += c["summary"]["disputed_amount"]
        w["secured"] += c["summary"].get("secured_amount", 0.0)
        if c["summary"].get("minutes_to_first_freeze") is not None:
            w["ftf"].append(c["summary"]["minutes_to_first_freeze"])
    cases_per_week = [{"week_start": k, "count": v["count"]} for k, v in sorted(weeks.items())]
    amounts_per_week = [{"week_start": k, "disputed": round(v["disputed"], 2),
                         "secured": round(v["secured"], 2)} for k, v in sorted(weeks.items())]
    time_to_first_freeze = []
    for k, v in sorted(weeks.items()):
        if v["ftf"]:
            v["ftf"].sort()
            time_to_first_freeze.append({"week_start": k,
                                          "median_minutes": v["ftf"][len(v["ftf"]) // 2]})

    risk_distribution = {"high": 0, "medium": 0, "suppressed": 0}
    rule_hits = {"rapid_cash_out": 0, "repeat_mule": 0, "new_account": 0,
                 "suppressed_false_positives": 0}
    by_source = {"staff": 0, "ussd": 0, "branch": 0}
    for c in cases:
        by_source[c.get("source", "staff")] = by_source.get(c.get("source", "staff"), 0) + 1
        for n in c["nodes"]:
            if n["risk_level"] == "HIGH": risk_distribution["high"] += 1
            elif n["risk_level"] == "MEDIUM": risk_distribution["medium"] += 1
            elif n["risk_level"] == "SUPPRESSED": risk_distribution["suppressed"] += 1
            for r in n.get("rules", []):
                if r["label"] == "Rapid Cash-Out": rule_hits["rapid_cash_out"] += 1
                elif r["label"] == "Repeat Mule Account": rule_hits["repeat_mule"] += 1
                elif r["label"] == "Newly Opened Account": rule_hits["new_account"] += 1
            if n.get("legitimate_business") and n.get("rules"):
                rule_hits["suppressed_false_positives"] += 1

    by_branch = {}
    for c in cases:
        code = c["victim"]["account_id"][:3]
        b = by_branch.setdefault(code, {"branch_code": code,
                                        "branch_name": c["victim"]["branch_name"],
                                        "cases": 0, "disputed_amount": 0.0})
        b["cases"] += 1
        b["disputed_amount"] = round(b["disputed_amount"] + c["summary"]["disputed_amount"], 2)

    return jsonify({
        "kpis": {
            "total_cases": total_cases,
            "total_disputed": round(total_disputed, 2),
            "total_secured": round(total_secured, 2),
            "secured_rate": secured_rate,
            "median_minutes_to_first_freeze": med_ftf,
            "false_positives_suppressed": suppressed,
            "ussd_reports": by_source.get("ussd", 0),
            "branch_reports": by_source.get("branch", 0),
        },
        "cases_per_week": cases_per_week,
        "amounts_per_week": amounts_per_week,
        "risk_distribution": risk_distribution,
        "rule_hits": rule_hits,
        "by_branch": list(by_branch.values()),
        "reports_by_channel": by_source,
        "time_to_first_freeze": time_to_first_freeze,
        "data_note": "Includes simulated historical data",
    })


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------
def _audit_query_from_params(args):
    where, params = [], []
    user = (args.get("user") or "").strip()
    action = (args.get("action") or "").strip()
    case_id = (args.get("case_id") or "").strip()
    date_from = (args.get("date_from") or "").strip()
    date_to = (args.get("date_to") or "").strip()

    if user:
        where.append("username = ?")
        params.append(user)
    if action:
        where.append("action = ?")
        params.append(action)
    if case_id:
        where.append("case_id = ?")
        params.append(case_id)
    if date_from:
        where.append("ts >= ?")
        params.append(date_from)
    if date_to:
        where.append("ts <= ?")
        params.append(date_to)

    sql_where = (" WHERE " + " AND ".join(where)) if where else ""
    return sql_where, params


@app.route("/api/audit-log")
@requires("view_audit_log")
def api_audit_log():
    limit = min(int(request.args.get("limit", 100)), 500)
    offset = max(int(request.args.get("offset", 0)), 0)

    sql_where, params = _audit_query_from_params(request.args)

    conn = db.connect()
    total = conn.execute(
        f"SELECT COUNT(*) c FROM audit_log{sql_where}", params
    ).fetchone()["c"]
    rows = conn.execute(
        f"SELECT id, ts, username, role, action, case_id, account_id, detail "
        f"FROM audit_log{sql_where} ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [limit, offset],
    ).fetchall()
    conn.close()

    items = []
    for r in rows:
        items.append({
            "id": r["id"],
            "ts": r["ts"],
            "username": r["username"],
            "role": r["role"],
            "action": r["action"],
            "case_id": r["case_id"],
            "account_id": mask_detail(r["account_id"] or ""),
            "detail": mask_detail(r["detail"] or ""),
        })
    return jsonify({"items": items, "total": total,
                    "limit": limit, "offset": offset})


@app.route("/api/audit-log/export.csv")
@requires("export_audit_log")
def api_audit_log_csv():
    sql_where, params = _audit_query_from_params(request.args)

    conn = db.connect()
    rows = conn.execute(
        f"SELECT ts, username, role, action, case_id, account_id, detail "
        f"FROM audit_log{sql_where} ORDER BY id DESC",
        params,
    ).fetchall()
    conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ts", "username", "role", "action", "case_id",
                     "account_id", "detail"])
    for r in rows:
        writer.writerow([
            r["ts"], r["username"] or "", r["role"] or "",
            r["action"], r["case_id"] or "",
            mask_detail(r["account_id"] or ""),
            mask_detail(r["detail"] or ""),
        ])

    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition":
                "attachment; filename=argus-audit-log.csv"
        },
    )


# ===========================================================================
# Branch Desk
# ===========================================================================
def _branch_rate_limit(action, key):
    cutoff = (utc_now() - timedelta(hours=1)).replace(microsecond=0).isoformat()
    conn = db.connect()
    row = conn.execute(
        "SELECT COUNT(*) c FROM audit_log WHERE action=? AND username=? AND ts>=?",
        (action, key, cutoff),
    ).fetchone()
    conn.close()
    limit = (BRANCH_MAX_CHECKS_PER_HOUR if action == "branch_report_checked"
             else BRANCH_MAX_REPORTS_PER_HOUR)
    return (row["c"] < limit)


def _record_branch_check(username, role):
    conn = db.connect()
    db.audit(conn, username, role, "branch_report_checked")
    conn.commit(); conn.close()


@app.route("/api/branch/reports/check", methods=["POST"])
@requires("submit_branch_report")
@csrf_protect
def api_branch_check():
    if not _branch_rate_limit("branch_report_checked", g.user["username"]):
        return jsonify({"error": "Too many checks. Try again later."}), 429

    data = request.get_json() or {}
    raw = data.get("account_number", "")
    customer_name = (data.get("customer_name") or "").strip()

    acc_id, err = parse_account(raw)
    if err:
        return jsonify({"error": err}), 422

    if len(customer_name) < 2 or len(customer_name) > 80:
        return jsonify({"error": "customer_name must be 2-80 characters"}), 422
    allowed = set("abcdefghijklmnopqrstuvwxyz"
                  "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                  " '.-")
    if any(ch not in allowed for ch in customer_name):
        return jsonify({"error": "customer_name contains disallowed characters"}), 422

    import json as _json
    with open("data/accounts.json") as f:
        accounts = {a["account_id"]: a for a in _json.load(f)}

    _record_branch_check(g.user["username"], g.user["role"])

    holder = accounts.get(acc_id)
    if not holder:
        return jsonify({
            "account_found": False,
            "branch_name": None,
            "class_name": None,
            "name_check": "mismatch",
        })

    name_check = compare_names(customer_name, holder.get("name", ""))
    from constants import BRANCH_CODES, CLASS_CODES
    return jsonify({
        "account_found": True,
        "branch_name": BRANCH_CODES.get(acc_id[:3], acc_id[:3]),
        "class_name": CLASS_CODES.get(acc_id[3:6], {}).get("name", "Unknown"),
        "name_check": name_check,
    })


@app.route("/api/branch/reports", methods=["POST"])
@requires("submit_branch_report")
@csrf_protect
def api_branch_submit():
    if not _branch_rate_limit("branch_report_submitted", g.user["username"]):
        return jsonify({"error": "Too many reports. Try again later."}), 429

    data = request.get_json() or {}
    raw = data.get("account_number", "")
    customer_name = (data.get("customer_name") or "").strip()
    reported_amount = data.get("reported_amount")
    id_verified = bool(data.get("id_verified"))
    name_check_ack = bool(data.get("name_check_ack"))
    customer_phone = (data.get("customer_phone") or "").strip()

    acc_id, err = parse_account(raw)
    if err:
        return jsonify({"error": err}), 422

    if len(customer_name) < 2 or len(customer_name) > 80:
        return jsonify({"error": "customer_name must be 2-80 characters"}), 422
    allowed = set("abcdefghijklmnopqrstuvwxyz"
                  "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                  " '.-")
    if any(ch not in allowed for ch in customer_name):
        return jsonify({"error": "customer_name contains disallowed characters"}), 422

    if not id_verified:
        return jsonify({"error": "id_verified must be true"}), 422

    if customer_phone:
        import re as _re
        if not _re.match(r"^0\d{9}$", customer_phone):
            return jsonify({"error": "customer_phone must match ^0\\d{9}$"}), 422

    import json as _json
    with open("data/accounts.json") as f:
        accounts = {a["account_id"]: a for a in _json.load(f)}
    holder = accounts.get(acc_id)
    if not holder:
        return jsonify({"error": "Account not found"}), 422

    name_check = compare_names(customer_name, holder.get("name", ""))
    if name_check != "match" and not name_check_ack:
        return jsonify({"error": "name_check_ack required when name does not match"}), 422

    from constants import mask_phone, BRANCH_CODES
    br_code = g.user.get("branch_code")
    if not br_code:
        return jsonify({"error": "branch role has no branch_code"}), 422
    br_name = BRANCH_CODES.get(br_code, br_code)

    conn = db.connect()
    try:
        try:
            case = intake.create_case_from_report(
                conn,
                source="branch",
                victim_account=acc_id,
                reported_amount=reported_amount,
                opened_by=g.user["username"],
                opened_by_role=g.user["role"],
                extras={
                    "branch_report": {
                        "reporting_branch_code": br_code,
                        "reporting_branch_name": br_name,
                        "submitted_by": g.user["username"],
                        "submitted_by_name": g.user["name"],
                        "submitted_by_role": g.user["role"],
                        "customer_name_given": customer_name,
                        "customer_phone_masked": mask_phone(customer_phone) if customer_phone else None,
                        "name_check_status": name_check,
                        "name_check_ack": name_check_ack,
                        "id_verified": True,
                    },
                },
            )
        except intake.DuplicateCase as d:
            conn.rollback()
            return jsonify({"error": "case already exists", "reference": d.case_id}), 409
        except intake.IntakeError as e:
            conn.rollback()
            return jsonify({"error": e.message}), e.http_status

        ac = case.get("amount_check") or {}
        db.audit_branch_report(
            conn, g.user["username"], g.user["role"],
            case["case_id"], acc_id,
            reported_amount,
            ac.get("status"),
            name_check,
        )
        conn.commit()
    finally:
        try: conn.close()
        except Exception: pass

    status_label = _branch_status_label(case)
    return jsonify({
        "reference": case["case_id"],
        "status_label": status_label,
        "amount_check": {"status": ac.get("status")},
        "submitted_at": case["opened_at"],
    }), 201


@app.route("/api/branch/reports")
@requires("view_branch_reports")
def api_branch_list():
    limit = min(int(request.args.get("limit", 50)), 200)
    offset = int(request.args.get("offset", 0))
    br_code = g.user.get("branch_code")
    if not br_code:
        return jsonify({"items": [], "total": 0})

    conn = db.connect()
    rows = conn.execute(
        "SELECT case_id, opened_at, source, reporting_branch, payload_json "
        "FROM cases "
        "WHERE source='branch' AND reporting_branch=? "
        "ORDER BY opened_at DESC",
        (br_code,),
    ).fetchall()
    conn.close()

    items = []
    for r in rows:
        p = json.loads(r["payload_json"])
        br = p.get("branch_report") or {}
        items.append({
            "reference": r["case_id"],
            "submitted_at": p.get("opened_at"),
            "submitted_by": br.get("submitted_by_name") or br.get("submitted_by"),
            "customer_name": br.get("customer_name_given"),
            "account_masked": mask_account(p["victim"]["account_id"]),
            "reported_amount": p.get("reported_amount"),
            "status_label": _branch_status_label(p),
        })

    total = len(items)
    items = items[offset:offset + limit]
    return jsonify({"items": items, "total": total})


@app.route("/api/branch/reports/<reference>")
@requires("view_branch_reports")
def api_branch_detail(reference):
    br_code = g.user.get("branch_code")
    conn = db.connect()
    row = conn.execute(
        "SELECT payload_json, reporting_branch FROM cases WHERE case_id=?",
        (reference,),
    ).fetchone()
    conn.close()
    if not row or row["reporting_branch"] != br_code:
        return jsonify({"error": "not found"}), 404
    p = json.loads(row["payload_json"])
    br = p.get("branch_report") or {}

    timeline = []
    for ev in p.get("timeline", []):
        e = ev.get("event", "")
        if e.startswith("Case opened") or e.startswith("Reported at") \
                or e.startswith("Triage completed") or e.startswith("Case closed") \
                or e.startswith("Case opened (Needs triage"):
            timeline.append({"ts": ev.get("ts"), "event": e})

    return jsonify({
        "reference": p["case_id"],
        "submitted_at": p.get("opened_at"),
        "submitted_by": br.get("submitted_by_name") or br.get("submitted_by"),
        "customer_name": br.get("customer_name_given"),
        "account_masked": mask_account(p["victim"]["account_id"]),
        "reported_amount": p.get("reported_amount"),
        "status_label": _branch_status_label(p),
        "timeline": timeline,
    })


def _branch_status_label(payload):
    status = payload.get("status")
    if status == "Closed":
        return f"Closed - {payload.get('outcome') or 'no outcome'}"
    if status == "Needs triage" or payload.get("needs_triage"):
        return "Received - amount could not be matched, under review"
    return "Under investigation"


# ===========================================================================
# Mule registry (blacklist)
# ===========================================================================
@app.route("/api/account-opening/check", methods=["POST"])
@requires("view")
@csrf_protect
def api_account_opening_check():
    data = request.get_json() or {}
    ghana_card = (data.get("ghana_card") or "").strip().upper()
    if not ghana_card:
        return jsonify({"error": "ghana_card required"}), 422

    conn = db.connect()
    row = conn.execute(
        "SELECT * FROM blacklist_registry WHERE ghana_card=?", (ghana_card,)
    ).fetchone()
    conn.close()

    if not row:
        return jsonify({"status": "clear", "ghana_card": ghana_card})

    if row["status"] == "cleared":
        return jsonify({"status": "clear", "ghana_card": ghana_card})

    if row["status"] == "review_pending":
        return jsonify({
            "status": "review_pending",
            "ghana_card": ghana_card,
            "message": "This Ghana Card is under compliance review."
        })

    if row["status"] == "active":
        return jsonify({
            "status": "blocked",
            "ghana_card": ghana_card,
            "message": "This application cannot proceed. Refer the customer to a supervisor."
        })

    return jsonify({"status": "clear", "ghana_card": ghana_card})


@app.route("/api/account-opening/submit", methods=["POST"])
@requires("view")
@csrf_protect
def api_account_opening_submit():
    data = request.get_json() or {}
    ghana_card = (data.get("ghana_card") or "").strip().upper()
    review_flag = bool(data.get("review_flag"))

    if not ghana_card:
        return jsonify({"error": "Missing required fields"}), 422

    conn = db.connect()
    row = conn.execute(
        "SELECT * FROM blacklist_registry WHERE ghana_card=?", (ghana_card,)
    ).fetchone()

    if row and row["status"] == "active":
        conn.close()
        return jsonify({"error": "This Ghana Card is blocked in the mule registry."}), 403

    db.audit(
        conn, g.user["username"], g.user["role"], "account_opened",
        detail=f"ghana_card={ghana_card[:6]}… review={review_flag}"
    )
    conn.commit(); conn.close()

    return jsonify({
        "ok": True,
        "message": "Application submitted successfully.",
        "review_flagged": review_flag
    })


@app.route("/api/blacklist")
@requires("view")
def api_blacklist_list():
    conn = db.connect()
    rows = conn.execute(
        "SELECT ghana_card, account_ids, case_ids, first_flagged_at,"
        " last_flagged_at, total_flagged_amount, reasons, status"
        " FROM blacklist_registry ORDER BY last_flagged_at DESC"
    ).fetchall()
    conn.close()
    items = []
    for r in rows:
        items.append({
            "ghana_card": r["ghana_card"],
            "account_ids": json.loads(r["account_ids"]),
            "case_ids": json.loads(r["case_ids"]),
            "first_flagged_at": r["first_flagged_at"],
            "last_flagged_at": r["last_flagged_at"],
            "total_flagged_amount": r["total_flagged_amount"],
            "reasons": json.loads(r["reasons"]),
            "status": r["status"],
        })
    return jsonify({"items": items, "total": len(items)})


@app.route("/api/cases/<case_id>/blacklist", methods=["POST"])
@login_required
@csrf_protect
def api_blacklist_add(case_id):
    if g.user["role"] != "supervisor":
        return jsonify({"error": "Only supervisors can blacklist accounts."}), 403

    data = request.get_json() or {}
    account_id = data.get("account_id")
    note = (data.get("note") or "").strip()

    conn = db.connect()
    case = db.load_case(conn, case_id)
    if not case:
        conn.close(); return jsonify({"error": "case not found"}), 404
    node = next((n for n in case.get("nodes", []) if n["account_id"] == account_id), None)
    if not node:
        conn.close(); return jsonify({"error": "account not in case"}), 404
    if node["risk_level"] not in ("HIGH", "MEDIUM"):
        conn.close(); return jsonify({"error": "only HIGH or MEDIUM risk nodes can be blacklisted"}), 422

    import json as _json
    with open("data/accounts.json") as f:
        accounts = {a["account_id"]: a for a in _json.load(f)}
    acc = accounts.get(account_id)
    if not acc or not acc.get("ghana_card"):
        conn.close(); return jsonify({"error": "account has no Ghana Card on record"}), 422

    ghana_card = acc["ghana_card"]
    now = utc_now().isoformat()
    row = conn.execute(
        "SELECT * FROM blacklist_registry WHERE ghana_card=?", (ghana_card,)
    ).fetchone()

    if row:
        case_ids = json.loads(row["case_ids"])
        if case_id not in case_ids:
            case_ids.append(case_id)
        reasons = set(json.loads(row["reasons"]))
        for r in node.get("rules", []):
            reasons.add(r["label"])
        conn.execute(
            "UPDATE blacklist_registry SET case_ids=?, last_flagged_at=?,"
            " total_flagged_amount = total_flagged_amount + ?, reasons=?"
            " WHERE ghana_card=?",
            (json.dumps(case_ids), now, node["estimated_held"],
             json.dumps(sorted(reasons)), ghana_card)
        )
    else:
        conn.execute(
            "INSERT INTO blacklist_registry "
            "(ghana_card, account_ids, case_ids, first_flagged_at,"
            " last_flagged_at, total_flagged_amount, reasons, status) "
            "VALUES (?,?,?,?,?,?,?, 'active')",
            (ghana_card, json.dumps([account_id]), json.dumps([case_id]),
             now, now, node["estimated_held"],
             json.dumps(sorted(r["label"] for r in node.get("rules", []))))
        )

    _log(case, f"Blacklisted {account_id} (Ghana Card {ghana_card[:6]}…) via case", g.user)
    db.save_case(conn, case)
    db.audit(conn, g.user["username"], g.user["role"], "blacklist_add",
             case_id=case_id, account_id=account_id,
             detail=f"ghana_card={ghana_card[:6]}… note={note}")

    sups = conn.execute(
        "SELECT username FROM users WHERE role='supervisor' AND username != ?",
        (g.user["username"],)
    ).fetchall()
    for s in sups:
        notify(
            conn, recipient_username=s["username"],
            actor_username=g.user["username"], actor_role=g.user["role"],
            kind="blacklist_request", case_id=case_id, account_id=account_id,
            message=f"Blacklist request on {case_id} from {g.user['username']}"
        )

    conn.commit(); conn.close()
    return jsonify({"ok": True, "ghana_card": ghana_card})


@app.route("/api/blacklist/<ghana_card>/clear", methods=["POST"])
@requires("approve_freeze")
@csrf_protect
def api_blacklist_clear(ghana_card):
    data = request.get_json() or {}
    reason = (data.get("reason") or "").strip()
    if not reason:
        return jsonify({"error": "reason required"}), 422

    conn = db.connect()
    row = conn.execute(
        "SELECT * FROM blacklist_registry WHERE ghana_card=?", (ghana_card.upper(),)
    ).fetchone()
    if not row:
        conn.close(); return jsonify({"error": "not found"}), 404

    now = utc_now().isoformat()
    conn.execute(
        "UPDATE blacklist_registry SET status='cleared', last_flagged_at=?"
        " WHERE ghana_card=?",
        (now, ghana_card.upper())
    )
    db.audit(conn, g.user["username"], g.user["role"], "blacklist_clear",
             detail=f"ghana_card={ghana_card[:6]}… reason={reason}")

    sups = conn.execute(
        "SELECT username FROM users WHERE role='supervisor'"
    ).fetchall()
    for s in sups:
        notify(
            conn, recipient_username=s["username"],
            actor_username=g.user["username"], actor_role=g.user["role"],
            kind="blacklist_cleared", case_id=None,
            message=f"Ghana Card {ghana_card[:6]}… cleared by {g.user['username']}"
        )

    conn.commit(); conn.close()
    return jsonify({"ok": True})


# ===========================================================================
# USSD simulator
# ===========================================================================
_sim_token = None
_sim_token_lock = threading.Lock()


def _get_sim_token():
    global _sim_token
    with _sim_token_lock:
        if _sim_token is None:
            _sim_token = secrets.token_urlsafe(24)
        return _sim_token


def _default_port(scheme):
    return 443 if scheme == "https" else 80


def _origin_variants(host_url):
    u = urlparse(host_url)
    scheme = u.scheme or "http"
    host = u.hostname or "127.0.0.1"
    server_port = u.port if u.port is not None else _default_port(scheme)

    variants = set()
    schemes = {"http", "https"}
    hosts = {host, "127.0.0.1", "localhost"}
    ports = {server_port, 80, 443, 5000, 8000, 8080}
    for s in schemes:
        for h in hosts:
            for p in ports:
                variants.add((s, h, p))
    return variants


def _origin_matches(origin, allowed_variants):
    if not origin:
        return True
    try:
        o = urlparse(origin)
    except ValueError:
        return False
    if not o.scheme or not o.hostname:
        return False
    try:
        port = o.port if o.port is not None else _default_port(o.scheme)
    except ValueError:
        return False
    return (o.scheme, o.hostname, port) in allowed_variants


def _redact_chain_for_inspector(text):
    if not text:
        return ""
    out = []
    for p in text.split("*"):
        if p.isdigit() and 4 <= len(p) <= 6:
            out.append("****")
        elif p.isdigit() and len(p) == 13:
            out.append(p[:3] + "******" + p[-4:])
        else:
            out.append(p)
    return "*".join(out)


@app.route("/ussd-sim")
def ussd_sim_page():
    if not USSD_SIM_ENABLED:
        return "Not enabled.", 404
    from ussd.subscribers import REGISTRY
    subs = [{"phone": p, "name": v["name"]} for p, v in REGISTRY.items()]
    subs.append({"phone": "0200000004", "name": "Unregistered SIM"})
    return render_template(
        "ussd_sim.html",
        sim_token=_get_sim_token(),
        demo_mode=DEMO_MODE,
        subscribers_json=json.dumps(subs),
    )


@app.route("/ussd-sim/_debug")
def ussd_sim_debug():
    if not USSD_DEBUG_ENABLED:
        return "Not found.", 404
    return jsonify({
        "sim_token": _get_sim_token(),
        "host_url": request.host_url,
        "expected_origin_prefixes": sorted(
            f"{s}://{h}:{p}" for (s, h, p) in _origin_variants(request.host_url)
        ),
    })


@app.route("/ussd-sim/gateway", methods=["POST"])
def ussd_sim_gateway():
    if not USSD_SIM_ENABLED:
        return jsonify({"error": "disabled"}), 404

    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    allowed = _origin_variants(request.host_url)
    if not _origin_matches(origin, allowed):
        app.logger.warning(
            "ussd-sim gateway 403: origin=%r allowed=%r", origin, sorted(allowed)
        )
        return jsonify({"error": "forbidden"}), 403

    if request.headers.get("X-Sim-Token", "") != _get_sim_token():
        app.logger.warning(
            "ussd-sim gateway 403: bad sim token (header=%r)",
            request.headers.get("X-Sim-Token"),
        )
        return jsonify({"error": "forbidden"}), 403

    data = request.get_json(silent=True) or {}
    sim_id = (data.get("sim_id") or "").strip()

    from ussd.subscribers import REGISTRY
    if not sim_id or sim_id == "0200000004":
        return jsonify({
            "type": "END",
            "message": "END This number is not registered for GCB services.",
            "latency_ms": 0, "log": [],
        })
    if sim_id not in REGISTRY:
        return jsonify({"error": "unknown sim"}), 400

    form = {
        "sessionId": data.get("session_id") or "",
        "serviceCode": data.get("service_code") or "*442#",
        "phoneNumber": sim_id,
        "networkCode": "gh",
        "text": data.get("text") or "",
    }

    import time as _time
    t0 = _time.monotonic()
    result = ussd_handler.handle_callback(form)
    latency = int((_time.monotonic() - t0) * 1000)

    if (not isinstance(result, tuple) or len(result) != 2
            or not isinstance(result[0], str)
            or not isinstance(result[1], int)):
        app.logger.error(
            "ussd_sim_gateway: handle_callback violated contract: %r", result
        )
        return jsonify({
            "type": "END",
            "message": "END Service temporarily unavailable.",
            "latency_ms": latency,
            "log": [],
        })

    body, _status = result
    rtype = "CON" if body.startswith("CON ") else "END"
    redacted = _redact_chain_for_inspector(form["text"])

    return jsonify({
        "type": rtype,
        "message": body,
        "latency_ms": latency,
        "log": [{"direction": "→", "redacted_text": redacted}],
    })


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    app.run(host=HOST, port=int(os.environ.get("PORT", 5000)), debug=DEBUG)
