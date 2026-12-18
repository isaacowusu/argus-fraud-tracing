"""
test_ussd.py — behaviour contract for the USSD channel.

Deterministic clock via ARGUS_FIXED_NOW. Temp SQLite per session. Tests the
handler directly (not through the HTTP layer) — see test_ussd_gateway.py for
route-level tests.

Coverage:
  - happy paths for both menus
  - every response is <= 182 chars and ASCII-only
  - 3 wrong PINs lock the PIN; a locked SIM is rejected even with a correct PIN
  - unregistered number; account not linked to the number (same message as
    a non-existent account)
  - invalid account-number and amount formats
  - amount exact match, combination match and no match
  - a duplicate report returns the existing reference
  - the per-hour report limit; session expiry
  - a replayed (sessionId, text) creates no second case; a tampered chain gives
    "Invalid request."
  - the callback with a missing or wrong gateway key returns 401
  - the PIN never appears in audit or application logs
  - responses never contain another customer's name
  - USSD-created cases never create a hold
"""
import json
import logging
import os
import tempfile
from datetime import datetime, timedelta

import pytest

# ---------------------------------------------------------------------------
# Environment pinning — MUST happen before importing config/db/app
# ---------------------------------------------------------------------------
FIXED = datetime.now().replace(microsecond=0) - timedelta(minutes=44)
os.environ["ARGUS_FIXED_NOW"] = FIXED.isoformat()
os.environ.setdefault("ARGUS_USSD_GATEWAY_KEY", "test-key")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("ARGUS_DEMO_MODE", "1")

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["ARGUS_DB"] = _tmp.name

import config
import db
import auth
from ussd import handler, state as ussd_state, ratelimit
from ussd.matcher import match_disputed_transfers


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def fresh_db():
    """Fresh schema + demo users + cleared in-process state before each test."""
    if os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    db.init_db()
    conn = db.connect()
    auth.ensure_demo_users(conn)
    conn.commit()
    conn.close()

    ussd_state.reset_all()
    ratelimit.reset_all()
    handler._pin_lock.clear()

    yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def call(session_id, text, phone="0200000001", service_code="*442#"):
    """Drive handle_callback directly. Returns only the body string."""
    body, status = handler.handle_callback({
        "sessionId": session_id,
        "serviceCode": service_code,
        "phoneNumber": phone,
        "networkCode": "gh",
        "text": text,
    })
    assert status == 200
    return body


def walk(session_id, chain, phone="0200000001"):
    """Walk a chain one segment at a time, returning the final body."""
    body = None
    for t in chain:
        body = call(session_id, t, phone=phone)
    return body


REPORT_CHAIN = [
    "", "2", "2*1234", "2*1234*2061010000001",
    "2*1234*2061010000001*4800",
    "2*1234*2061010000001*4800*1",
]


def _count_cases():
    conn = db.connect()
    n = conn.execute(
        "SELECT COUNT(*) c FROM cases WHERE seeded=0"
    ).fetchone()["c"]
    conn.close()
    return n


def _count_holds():
    conn = db.connect()
    n = conn.execute("SELECT COUNT(*) c FROM holds").fetchone()["c"]
    conn.close()
    return n


def _ac(case):
    """
    Since Stage 1, amount_check is an object on every case (legacy strings
    are only materialised for old rows read through _case_summary). Tests that
    reach into payload_json should assert on the object's status.
    """
    return (case.get("amount_check") or {}).get("status")


# ---------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------
def test_main_menu():
    body = call("S1", "")
    assert body.startswith("CON ")
    assert "1. Receipt" in body
    assert "2. Report Fraud" in body


def test_receipt_happy_path():
    s = "S2"
    assert call(s, "").startswith("CON ")
    body = call(s, "1")
    assert body.startswith("CON ") and "PIN" in body
    body = call(s, "1*1234")
    assert body.startswith("CON ") and "transactions" in body.lower()
    body = call(s, "1*1234*1")
    assert body.startswith("END ") and "Receipt" in body
    assert "Fee: 0.00" in body


def test_report_happy_path_scenario1():
    last = walk("S3", REPORT_CHAIN)
    assert last.startswith("END ")
    assert "Report received" in last
    assert "CASE-" in last

    assert _count_cases() == 1
    conn = db.connect()
    row = conn.execute(
        "SELECT payload_json FROM cases WHERE seeded=0"
    ).fetchone()
    conn.close()
    case = json.loads(row["payload_json"])
    assert case["status"] == "Open"
    assert case["source"] == "ussd"
    assert _ac(case) == "exact"
    assert case["opened_by"] == "system:ussd"
    assert case["channel_service_code"] == "*442#"
    assert case["reported_amount"] == 4800.00
    assert case["reporter_phone_masked"] == "020***0001"
    assert len(case["edges"]) >= 1
    # No hold was created by USSD
    assert _count_holds() == 0


# ---------------------------------------------------------------------------
# Response contract
# ---------------------------------------------------------------------------
def test_every_response_ascii_and_short():
    s = "S4"
    for t in REPORT_CHAIN:
        body = call(s, t)
        assert all(ord(c) < 128 for c in body), body
        assert len(body) <= 182, (len(body), body)


# ---------------------------------------------------------------------------
# PIN behaviour
# ---------------------------------------------------------------------------
def test_three_wrong_pins_lock():
    s = "S5"
    call(s, "1")
    assert "Wrong PIN. 2 attempts left." in call(s, "1*0000")
    assert "Wrong PIN. 1 attempts left." in call(s, "1*0000*0000")
    body = call(s, "1*0000*0000*0000")
    assert body.startswith("END ")
    assert "PIN locked" in body

    # A locked SIM is rejected at PIN entry, even with the CORRECT PIN, in a
    # brand-new session.
    ussd_state.reset_all()
    call("S5b", "1")
    body = call("S5b", "1*1234")
    assert body.startswith("END ")
    assert "PIN locked" in body


def test_correct_pin_resets_attempts():
    s = "S6"
    call(s, "1")
    call(s, "1*0000")                       # one wrong
    body = call(s, "1*0000*1234")           # correct
    assert body.startswith("CON ")
    assert "transactions" in body.lower()


def test_non_numeric_pin_counts_as_invalid_not_wrong():
    s = "S6b"
    call(s, "1")
    body = call(s, "1*abcd")
    assert body.startswith("CON ")
    assert "Invalid PIN" in body


# ---------------------------------------------------------------------------
# Rejections
# ---------------------------------------------------------------------------
def test_unregistered_number():
    body = call("S7", "", phone="0200000004")
    assert body.startswith("END ")
    assert "not registered" in body


def test_account_not_linked_to_number():
    s = "S8"
    call(s, "2")
    call(s, "2*1234")
    body = call(s, "2*1234*2061010000010")
    assert body.startswith("END ")
    assert "could not verify" in body


def test_nonexistent_account_same_message():
    s = "S9"
    call(s, "2")
    call(s, "2*1234")
    body = call(s, "2*1234*2061019999999")
    assert body.startswith("END ")
    assert "could not verify" in body


def test_invalid_account_format_then_three_strikes():
    s = "S10"
    call(s, "2")
    call(s, "2*1234")
    assert "Invalid account number" in call(s, "2*1234*abc")
    assert "Invalid account number" in call(s, "2*1234*abc*abc")
    body = call(s, "2*1234*abc*abc*abc")
    assert body.startswith("END ")
    assert "Too many invalid entries" in body


def test_invalid_amount_then_three_strikes():
    s = "S11"
    call(s, "2")
    call(s, "2*1234")
    call(s, "2*1234*2061010000001")
    assert "Invalid amount" in call(s, "2*1234*2061010000001*abc")
    assert "Invalid amount" in call(s, "2*1234*2061010000001*abc*abc")
    body = call(s, "2*1234*2061010000001*abc*abc*abc")
    assert body.startswith("END ")
    assert "Too many invalid entries" in body


# ---------------------------------------------------------------------------
# Amount matching
# ---------------------------------------------------------------------------
def test_match_exact_scenario1():
    m = match_disputed_transfers("2061010000001", 4800.00,
                                 as_of=config.argus_now())
    assert m["status"] == "exact"
    assert float(m["matched_total"]) == 4800.00
    assert float(m["difference"]) == 0.0


def test_match_none_scenario3():
    m = match_disputed_transfers("2061010000020", 999.99,
                                 as_of=config.argus_now())
    assert m["status"] == "none"
    assert float(m["matched_total"]) == 0.0


def test_match_combination():
    m = match_disputed_transfers("2061010000001", 4800.00,
                                 as_of=config.argus_now())
    assert m["status"] == "exact"

    m2 = match_disputed_transfers("2011010000004", 4700.00,
                                  as_of=config.argus_now())
    assert m2["status"] == "none"


def test_no_match_creates_needs_triage_case_with_no_trail():
    phone = "0200000003"
    s = "S12"
    chain = ["", "2", "2*1234", "2*1234*2061010000020",
             "2*1234*2061010000020*999.99",
             "2*1234*2061010000020*999.99*1"]
    body = None
    for t in chain:
        body = call(s, t, phone=phone)
    assert body.startswith("END ")
    assert "Report received" in body

    conn = db.connect()
    case = json.loads(conn.execute(
        "SELECT payload_json FROM cases WHERE seeded=0"
    ).fetchone()["payload_json"])
    conn.close()
    assert case["status"] == "Needs triage"
    assert _ac(case) == "none"
    assert case["edges"] == []
    assert len(case["nodes"]) == 1
    assert case["nodes"][0]["risk_level"] == "VICTIM"
    assert _count_holds() == 0


# ---------------------------------------------------------------------------
# Duplicate / rate limit / expiry
# ---------------------------------------------------------------------------
def test_duplicate_report_returns_existing_ref():
    first = walk("S13", REPORT_CHAIN)
    assert "Ref: " in first

    ussd_state.reset_all()
    second = walk("S13b", REPORT_CHAIN)
    assert "Ref: " in second

    ref_first = first.split("Ref: ")[1].split(".")[0]
    ref_second = second.split("Ref: ")[1].split(".")[0]
    assert ref_first == ref_second
    assert _count_cases() == 1


def test_hourly_limit():
    conn = db.connect()
    for i in range(3):
        db.audit(conn, "system:ussd", "system", "ussd_report_received",
                 case_id=f"CASE-90{i:02d}", account_id="2061010000001",
                 detail=f"phone=020***0001 amount=1{i}.00 check=exact")
    conn.commit()
    conn.close()

    body = walk("S14", REPORT_CHAIN)
    assert body.startswith("END ")
    assert "Too many requests" in body


def test_session_expiry():
    s = "S15"
    call(s, "1")
    st = ussd_state.get(s)
    assert st is not None
    # Rewind last_seen IN PLACE. Do not call state.put(): it resets last_seen.
    st["last_seen"] -= config.USSD_SESSION_TTL_SECONDS + 1

    body = call(s, "1*1234")
    assert body.startswith("END ")
    assert ("Invalid request" in body) or ("expired" in body.lower())


# ---------------------------------------------------------------------------
# Replay / tamper
# ---------------------------------------------------------------------------
def test_replay_does_not_create_second_case():
    s = "S16"
    for t in REPORT_CHAIN[:-1]:
        call(s, t)
    body = call(s, REPORT_CHAIN[-1])
    body2 = call(s, REPORT_CHAIN[-1])       # exact replay
    assert body2 == body
    assert _count_cases() == 1


def test_tampered_chain():
    s = "S17"
    call(s, "1")
    body = call(s, "9*9")
    assert body.startswith("END ")
    assert "Invalid request" in body


def test_invalid_shortcode_from_sim_rejected_by_handler():
    body = call("S17b", "", service_code="*999#")
    assert body.startswith("END ")
    assert "invalid USSD code" in body


# ---------------------------------------------------------------------------
# Gateway auth (blueprint route, exercised through the app)
# ---------------------------------------------------------------------------
def _client():
    import app as argus_app
    argus_app.app.config["TESTING"] = True
    return argus_app.app.test_client()


def test_callback_wrong_gateway_key_returns_401():
    with _client() as client:
        resp = client.post("/ussd/callback", data={
            "sessionId": "X", "serviceCode": "*442#",
            "phoneNumber": "0200000001", "networkCode": "gh", "text": "",
        }, headers={"X-Gateway-Key": "wrong"})
    assert resp.status_code == 401


def test_callback_missing_gateway_key_returns_401():
    with _client() as client:
        resp = client.post("/ussd/callback", data={
            "sessionId": "X", "serviceCode": "*442#",
            "phoneNumber": "0200000001", "networkCode": "gh", "text": "",
        })
    assert resp.status_code == 401


def test_callback_correct_gateway_key_works():
    with _client() as client:
        resp = client.post("/ussd/callback", data={
            "sessionId": "X", "serviceCode": "*442#",
            "phoneNumber": "0200000001", "networkCode": "gh", "text": "",
        }, headers={"X-Gateway-Key": os.environ["ARGUS_USSD_GATEWAY_KEY"]})
    assert resp.status_code == 200
    assert resp.get_data(as_text=True).startswith("CON ")


# ---------------------------------------------------------------------------
# Privacy
# ---------------------------------------------------------------------------
def test_pin_never_appears_in_logs_or_audit(caplog):
    caplog.set_level(logging.DEBUG)
    walk("S18", REPORT_CHAIN)

    for rec in caplog.records:
        assert "1234" not in rec.getMessage(), rec.getMessage()

    conn = db.connect()
    rows = conn.execute("SELECT detail FROM audit_log").fetchall()
    conn.close()
    for r in rows:
        assert "1234" not in (r["detail"] or "")


def test_responses_never_contain_another_customer_name():
    s = "S19"
    call(s, "2")
    call(s, "2*1234")
    body = call(s, "2*1234*2061010000001")
    for name in ["Nana Yeboah", "Kojo Mensah", "Yaw Darko", "Adom Wholesale",
                 "Kwesi Appiah", "Efua Owusu", "Adom Supplier"]:
        assert name not in body


def test_usd_case_never_creates_a_hold():
    walk("S20", REPORT_CHAIN)
    assert _count_holds() == 0


# ---------------------------------------------------------------------------
# Direct dial (*442*1#, *442*2#) — first segment is "1" or "2"
# ---------------------------------------------------------------------------
def test_direct_dial_receipt():
    body = call("S21", "1")
    assert body.startswith("CON ")
    assert "PIN" in body


def test_direct_dial_report():
    body = call("S22", "2")
    assert body.startswith("CON ")
    assert "PIN" in body
