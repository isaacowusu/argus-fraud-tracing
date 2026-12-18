"""
USSD callback handler. Reused in-process by /ussd/callback and /ussd-sim/gateway.

Africa's Talking-style contract:
  POST form: sessionId, serviceCode, phoneNumber, networkCode, text
  Response: text/plain starting with "CON " (prompt) or "END " (terminal).

The public entry point `handle_callback(form)` returns `(body, status)`
where `body` is a plain `str` starting with "CON " or "END " and `status` is
an `int`. Every return path obeys this.

Case creation goes through intake.create_case_from_report so USSD shares the
same implementation as staff and (Stage 3) branch reports.
"""
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import timedelta

from flask import Blueprint, request, Response

import db
import intake
from config import (
    USSD_MAX_CHARS,
    USSD_PIN_MAX_ATTEMPTS,
    USSD_PIN_LOCK_MINUTES,
    USSD_MAX_REPORTS_PER_HOUR,
    USSD_AMOUNT_MAX,
    argus_now,
)
from constants import (
    mask_account, mask_phone, parse_account, branch_name, class_name,
)

from . import state, ratelimit, reports_window
from .subscribers import get_subscriber, verify_pin, owns_account

log = logging.getLogger("argus.ussd")

SHORT_CODE = "*442#"
CALLBACK_PATH = "/ussd/callback"

GATEWAY_KEY = os.environ.get("ARGUS_USSD_GATEWAY_KEY") or secrets.token_urlsafe(24)
if "ARGUS_USSD_GATEWAY_KEY" not in os.environ:
    log.warning(
        "ARGUS_USSD_GATEWAY_KEY not set — generated a random key for this run."
    )

REQUIRE_PIN = os.environ.get("ARGUS_USSD_REQUIRE_PIN", "1") == "1"

_pin_lock = {}
_pin_lock_lock = threading.Lock()

_AMOUNT_RE = re.compile(r"^\d{1,7}(\.\d{1,2})?$")
_monotonic = time.monotonic


# ===========================================================================
# PUBLIC ENTRY
# ===========================================================================
def handle_callback(form: dict) -> tuple:
    """
    USSD callback entry point.

    Contract (all callers rely on this):
        * returns ``(body, status)``
        * ``body`` is a plain ``str`` starting with ``"CON "`` or ``"END "``
        * ``status`` is an ``int`` (always ``200`` today)

    Chain-growth rule: each request's `text` must have exactly one more
    `*`-separated segment than the previous request's `text` for this
    sessionId. A repeated `text` is treated as an idempotent replay and
    returns the stored response. Any other mismatch is treated as tampering.
    """
    session_id = (form.get("sessionId") or "").strip()
    service_code = (form.get("serviceCode") or "").strip()
    phone = (form.get("phoneNumber") or "").strip()
    network = (form.get("networkCode") or "gh").strip() or "gh"
    text = form.get("text") or ""

    if not session_id or not phone:
        return "END Invalid request.", 200

    if service_code != SHORT_CODE:
        return "END Connection problem or invalid USSD code.", 200

    try:
        ip = request.remote_addr or "0.0.0.0"
    except RuntimeError:
        ip = "test"
    if not ratelimit.allow(f"ph:{phone}") or not ratelimit.allow(f"ip:{ip}"):
        return "END Too many requests. Try again later.", 200

    sub = get_subscriber(phone)
    if sub is None:
        return "END This number is not registered for GCB services.", 200

    sess = state.get(session_id)
    segs = text.split("*") if text else []
    last_input = segs[-1] if segs else ""

    if sess is None:
        if text not in ("", "1", "2"):
            return "END Invalid request.", 200
        sess = _new_session(session_id, phone, first_input=last_input)
        sess["chain"] = text
        state.put(session_id, sess)
        return _advance(sess, last_input)

    prev_chain = sess.get("chain", "")
    prev_segs = prev_chain.split("*") if prev_chain else []

    if text == prev_chain:
        return sess["last_response"], 200

    if len(segs) != len(prev_segs) + 1 or segs[:-1] != prev_segs:
        state.drop(session_id)
        return "END Invalid request.", 200

    sess["chain"] = text
    return _advance(sess, last_input)


# ===========================================================================
# Session model
# ===========================================================================
def _new_session(session_id, phone, first_input=""):
    return {
        "session_id": session_id,
        "phone": phone,
        "step": None,
        "answers": {},
        "invalid_count": 0,
        "pin_attempts": 0,
        "chain": "",
        "last_response": None,
        "created_at": argus_now().isoformat(),
        "pending_first": first_input,
    }


def _advance(sess, new_input):
    """
    Dispatch to the current step, store the STRING response, return (body, 200).

    `_dispatch` returns `(body_str, status_int)`; we store the string and
    return the tuple. Do NOT wrap the tuple again.
    """
    body, _status = _dispatch(sess, new_input)
    sess["last_response"] = body
    state.put(sess["session_id"], sess)
    return body, 200


# ===========================================================================
# Dispatch
# ===========================================================================
def _dispatch(sess, new_input):
    step = sess["step"]

    if step is None:
        first = sess.pop("pending_first", "")
        if first == "":
            sess["step"] = "menu"
            return _reply(sess, "CON GCB Services\n1. Receipt\n2. Report Fraud")
        if first == "1":
            sess["answers"]["flow"] = "receipt"
            if REQUIRE_PIN:
                sess["step"] = "pin"
                return _pin_prompt(sess)
            sess["step"] = "receipt_list"
            return _receipt_list(sess, phone=sess["phone"])
        if first == "2":
            sess["answers"]["flow"] = "report"
            if REQUIRE_PIN:
                sess["step"] = "pin"
                return _pin_prompt(sess)
            sess["step"] = "acct"
            return _reply(sess, "CON Enter your 13-digit GCB account number:")

    if step == "menu":
        if new_input == "1":
            sess["answers"]["flow"] = "receipt"
            if REQUIRE_PIN:
                sess["step"] = "pin"
                return _pin_prompt(sess)
            sess["step"] = "receipt_list"
            return _receipt_list(sess, phone=sess["phone"])
        if new_input == "2":
            sess["answers"]["flow"] = "report"
            if REQUIRE_PIN:
                sess["step"] = "pin"
                return _pin_prompt(sess)
            sess["step"] = "acct"
            return _reply(sess, "CON Enter your 13-digit GCB account number:")
        return _invalid(sess, "Please choose 1 or 2.")

    if step == "pin":
        return _handle_pin(sess, new_input)

    if step == "receipt_list":
        return _handle_receipt_pick(sess, new_input)

    if step == "acct":
        return _handle_account(sess, new_input)
    if step == "amount":
        return _handle_amount(sess, new_input)
    if step == "confirm":
        return _handle_confirm(sess, new_input)

    return "END Invalid request.", 200


def _pin_prompt(sess):
    return _reply(sess, "CON Enter your PIN:")


def _handle_pin(sess, new_input):
    phone = sess["phone"]
    with _pin_lock_lock:
        entry = _pin_lock.get(phone)
        if entry and entry.get("until") and _monotonic() < entry["until"]:
            return _reply(sess, "END PIN locked. Visit your nearest GCB branch.")

    if not new_input.isdigit() or not (4 <= len(new_input) <= 6):
        return _invalid(sess, "Invalid PIN. Try again.")

    if not verify_pin(phone, new_input):
        sess["pin_attempts"] += 1
        remaining = max(0, USSD_PIN_MAX_ATTEMPTS - sess["pin_attempts"])
        if remaining == 0:
            with _pin_lock_lock:
                _pin_lock[phone] = {
                    "fails": sess["pin_attempts"],
                    "until": _monotonic() + USSD_PIN_LOCK_MINUTES * 60,
                }
            return _reply(sess, "END PIN locked. Visit your nearest GCB branch.")
        return _reply(sess, f"CON Wrong PIN. {remaining} attempts left.")

    with _pin_lock_lock:
        _pin_lock.pop(phone, None)

    flow = sess["answers"].get("flow")
    if flow == "receipt":
        sess["step"] = "receipt_list"
        return _receipt_list(sess, phone=phone)
    sess["step"] = "acct"
    return _reply(sess, "CON Enter your 13-digit GCB account number:")


def _receipt_list(sess, phone):
    txs = _recent_transactions_for_phone(phone, limit=5)
    if not txs:
        return _reply(sess, "END No recent transactions on your account.")
    sess["answers"]["receipt_txs"] = txs
    lines = ["CON Last 5 transactions:"]
    for i, t in enumerate(txs, start=1):
        sign = "-" if t["direction"] == "out" else "+"
        ts = t["timestamp"][5:10].replace("-", "") + " " + t["timestamp"][11:16]
        lines.append(f"{i}. {sign}{abs(t['amount']):.2f} {ts}")
    lines.append("Choose 1-5:")
    sess["step"] = "receipt_list"
    return _reply(sess, "\n".join(lines))


def _handle_receipt_pick(sess, new_input):
    try:
        n = int(new_input)
    except ValueError:
        return _invalid(sess, "Choose a number from 1 to 5.")
    txs = sess["answers"].get("receipt_txs") or []
    if not (1 <= n <= len(txs)):
        return _invalid(sess, f"Choose a number from 1 to {len(txs)}.")
    t = txs[n - 1]
    ref = f"RCP-{t['tx_id']}"
    counterparty = t.get("counterparty") or ""
    masked_cp = mask_account(counterparty) if counterparty.isdigit() else counterparty
    body = (
        f"END Receipt {ref}\n"
        f"Amount: GHS {t['amount']:.2f}\n"
        f"To: {masked_cp or '-'}\n"
        f"When: {t['timestamp'][:16].replace('T', ' ')}\n"
        f"Fee: 0.00"
    )
    return _reply(sess, body)


def _handle_account(sess, new_input):
    account_id, err = parse_account(new_input)
    if err:
        return _invalid(sess, "Invalid account number. Try again.")
    if not owns_account(sess["phone"], account_id):
        return _reply(
            sess,
            "END We could not verify this account for your number.",
        )
    sess["answers"]["account_id"] = account_id
    sess["step"] = "amount"
    return _reply(sess, "CON Enter the amount lost (GHS):")


def _handle_amount(sess, new_input):
    s = new_input.strip()
    if not _AMOUNT_RE.match(s):
        return _invalid(sess, "Invalid amount. Try again.")
    amt = float(s)
    if amt <= 0 or amt > USSD_AMOUNT_MAX:
        return _invalid(sess, "Amount out of range. Try again.")
    sess["answers"]["amount"] = round(amt, 2)
    acct = sess["answers"]["account_id"]
    sess["step"] = "confirm"
    return _reply(
        sess,
        f"CON Report GHS {amt:.2f} fraud on acct {mask_account(acct)}?\n"
        f"1. Confirm\n2. Cancel",
    )


def _handle_confirm(sess, new_input):
    if new_input == "2":
        return _reply(sess, "END Report cancelled.")
    if new_input != "1":
        return _invalid(sess, "Choose 1 or 2.")

    phone = sess["phone"]
    account_id = sess["answers"]["account_id"]
    amount = sess["answers"]["amount"]
    phone_masked = mask_phone(phone)

    conn = db.connect()
    try:
        if reports_window.over_hourly_limit(conn, phone_masked):
            return _reply(sess, "END Too many requests. Try again later.")

        try:
            case_id, amount_check = _create_ussd_case(
                conn, account_id=account_id, amount=amount,
                phone_masked=phone_masked,
            )
        except intake.DuplicateCase as d:
            return _reply(
                sess,
                f"END Report received. Ref: {d.case_id}. A GCB officer will "
                f"contact you. GCB never asks for your PIN.",
            )

        db.audit(conn, "system:ussd", "system", "ussd_report_received",
                 case_id=case_id, account_id=account_id,
                 detail=f"phone={phone_masked} amount={amount:.2f} "
                        f"check={amount_check}")
        conn.commit()
    finally:
        conn.close()

    return _reply(
        sess,
        f"END Report received. Ref: {case_id}. A GCB officer will contact "
        f"you. GCB never asks for your PIN.",
    )


# ===========================================================================
# Argus side: case creation
# ===========================================================================
def _create_ussd_case(conn, account_id, amount, phone_masked):
    """
    Thin wrapper for USSD. Returns (case_id, amount_check_status) for
    compatibility with the existing USSD tests.

    All the work is done by intake.create_case_from_report. Does not commit —
    the caller (_handle_confirm) does, together with the audit row.
    """
    case = intake.create_case_from_report(
        conn,
        source="ussd",
        victim_account=account_id,
        reported_amount=amount,
        opened_by="system:ussd",
        opened_by_role=None,
        extras={
            "channel_service_code": SHORT_CODE,
            "reporter_phone_masked": phone_masked,
        },
    )
    ac = case.get("amount_check") or {}
    return case["case_id"], ac.get("status", "none")


# ===========================================================================
# helpers
# ===========================================================================
def _reply(sess, text):
    body = "".join(ch for ch in text if ord(ch) < 128)
    if len(body) > USSD_MAX_CHARS:
        body = body[: USSD_MAX_CHARS - 4] + "...\n"
    sess["last_response"] = body
    return body, 200


def _invalid(sess, message):
    sess["invalid_count"] += 1
    if sess["invalid_count"] >= 3:
        return _reply(sess, "END Too many invalid entries.")

    step = sess["step"]
    if step == "menu":
        return _reply(sess, f"CON {message}\n1. Receipt\n2. Report Fraud")
    if step == "confirm":
        acct = sess["answers"].get("account_id", "")
        amt = sess["answers"].get("amount", 0.0)
        return _reply(
            sess,
            f"CON {message}\nReport GHS {amt:.2f} fraud on acct "
            f"{mask_account(acct)}?\n1. Confirm\n2. Cancel",
        )
    return _reply(sess, f"CON {message}")


def _recent_transactions_for_phone(phone, limit=5):
    sub = get_subscriber(phone)
    if not sub or not sub["accounts"]:
        return []
    acct = sub["accounts"][0]
    import trace_engine
    _, transactions, _ = trace_engine._load()

    rows = []
    for t in transactions:
        if t["from"] == acct:
            rows.append({
                "tx_id": t["id"],
                "direction": "out",
                "amount": t["amount"],
                "timestamp": t["timestamp"],
                "counterparty": t["to"],
            })
        elif t["to"] == acct:
            rows.append({
                "tx_id": t["id"],
                "direction": "in",
                "amount": t["amount"],
                "timestamp": t["timestamp"],
                "counterparty": t["from"],
            })
    rows.sort(key=lambda t: t["timestamp"], reverse=True)
    return rows[:limit]


# ===========================================================================
# Flask blueprint — /ussd/callback
# ===========================================================================
bp = Blueprint("ussd", __name__)


@bp.route(CALLBACK_PATH, methods=["POST"])
def callback():
    key = request.headers.get("X-Gateway-Key", "")
    if not hmac.compare_digest(key, GATEWAY_KEY):
        return Response("", status=401, mimetype="text/plain")

    result = handle_callback(request.form)

    if (not isinstance(result, tuple) or len(result) != 2
            or not isinstance(result[0], str)
            or not isinstance(result[1], int)):
        log.error("ussd.callback: handle_callback violated contract: %r", result)
        return Response("END Service temporarily unavailable.",
                        status=200, mimetype="text/plain")

    body, status = result
    return Response(body, status=status, mimetype="text/plain")
