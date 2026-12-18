"""
test_ussd_gateway.py

Contract and behaviour tests for:
  POST /ussd-sim/gateway     (the simulator proxy)
  POST /ussd/callback        (the real telco-style gateway)
  GET  /ussd-sim/_debug      (gated diagnostic)
and for the handler that both routes share: ussd.handler.handle_callback.

Deterministic clock via ARGUS_FIXED_NOW. Fresh DB per test. No HTTP loopback.
"""
import json
import logging
import os
import tempfile
from datetime import datetime, timedelta

import pytest

# ---------------------------------------------------------------------------
# Environment pinning — must happen before importing config/db/app
# ---------------------------------------------------------------------------
FIXED = datetime.now().replace(microsecond=0) - timedelta(minutes=44)
os.environ["ARGUS_FIXED_NOW"] = FIXED.isoformat()
os.environ.setdefault("ARGUS_USSD_GATEWAY_KEY", "test-key")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("ARGUS_DEMO_MODE", "1")
os.environ.setdefault("ARGUS_USSD_DEBUG", "1")

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["ARGUS_DB"] = _tmp.name

import db
import auth
import app as argus_app
from ussd import handler as ussd_handler, state as ussd_state, ratelimit


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def fresh_db():
    if os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    db.init_db()
    conn = db.connect()
    auth.ensure_demo_users(conn)
    conn.commit()
    conn.close()

    ussd_state.reset_all()
    ratelimit.reset_all()
    ussd_handler._pin_lock.clear()

    yield


@pytest.fixture
def client():
    argus_app.app.config["TESTING"] = True
    with argus_app.app.test_client() as c:
        yield c


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _sim_token():
    return argus_app._get_sim_token()


def _post_gateway(client, session_id, text, *,
                  sim_id="0200000001", token=None,
                  origin="http://127.0.0.1:5000"):
    headers = {}
    if token is not None:
        headers["X-Sim-Token"] = token
    if origin is not None:
        headers["Origin"] = origin
    return client.post(
        "/ussd-sim/gateway",
        json={
            "sim_id": sim_id,
            "session_id": session_id,
            "service_code": "*442#",
            "text": text,
        },
        headers=headers,
    )


def _walk_report_flow(client, session_id, *, account="2061010000001",
                      amount="4800", pin="1234", token=None):
    """Build the chain one step at a time on the same session, then confirm."""
    tok = token if token is not None else _sim_token()
    chain = [
        "",
        "2",
        f"2*{pin}",
        f"2*{pin}*{account}",
        f"2*{pin}*{account}*{amount}",
        f"2*{pin}*{account}*{amount}*1",
    ]
    last = None
    for t in chain:
        r = _post_gateway(client, session_id, t, token=tok)
        assert r.status_code == 200, (t, r.get_data(as_text=True))
        last = r.get_json()
    return last


def _call_handler(text, *, session_id="C", phone="0200000001",
                  service_code="*442#"):
    return ussd_handler.handle_callback({
        "sessionId": session_id,
        "serviceCode": service_code,
        "phoneNumber": phone,
        "networkCode": "gh",
        "text": text,
    })


def _count_cases():
    conn = db.connect()
    n = conn.execute(
        "SELECT COUNT(*) c FROM cases WHERE seeded=0"
    ).fetchone()["c"]
    conn.close()
    return n


def _ac(case):
    """
    amount_check is an object on every case since Stage 1. Legacy strings are
    only materialised when reading old rows through _case_summary.
    """
    return (case.get("amount_check") or {}).get("status")


# ===========================================================================
# 1. handle_callback contract — every branch returns (str, int)
# ===========================================================================
@pytest.mark.parametrize("chain", [
    "",
    "1",
    "1*1234",
    "1*1234*1",
    "1*0000",
    "1*0000*0000",
    "1*0000*0000*0000",
    "2",
    "2*1234",
    "2*1234*abc",
    "2*1234*abc*abc",
    "2*1234*abc*abc*abc",
    "2*1234*2061010000001",
    "2*1234*2061010000001*0",
    "2*1234*2061010000001*4800",
    "2*1234*2061010000001*4800*2",
    "2*1234*2061010000001*4800*1",
])
def test_handle_callback_contract(chain):
    out = _call_handler(chain)
    assert isinstance(out, tuple) and len(out) == 2, out
    body, status = out
    assert isinstance(body, str), (chain, type(body), repr(body))
    assert body.startswith(("CON ", "END ")), (chain, body)
    assert isinstance(status, int), (chain, type(status))


def test_handle_callback_unregistered_number():
    out = _call_handler("", phone="0200000004")
    body, status = out
    assert isinstance(body, str) and body.startswith("END ")
    assert "not registered" in body
    assert isinstance(status, int)


def test_handle_callback_wrong_shortcode():
    out = _call_handler("", service_code="*999#")
    body, status = out
    assert isinstance(body, str) and body.startswith("END ")
    assert "invalid USSD code" in body
    assert isinstance(status, int)


def test_handle_callback_missing_session_or_phone():
    out = ussd_handler.handle_callback({
        "sessionId": "", "serviceCode": "*442#",
        "phoneNumber": "0200000001", "networkCode": "gh", "text": "",
    })
    body, status = out
    assert isinstance(body, str) and body.startswith("END ")
    assert isinstance(status, int)


def test_handle_callback_replay_returns_stored_string():
    s = "replay-1"
    first = _call_handler("", session_id=s)
    assert first[0].startswith("CON ")
    second = _call_handler("", session_id=s)
    assert isinstance(second[0], str)
    assert second[0] == first[0]
    assert second[1] == 200


# ===========================================================================
# 2. /ussd-sim/gateway — the route that used to 500
# ===========================================================================
def test_gateway_first_dial_returns_CON(client):
    r = _post_gateway(client, "S1", "", token=_sim_token())
    assert r.status_code == 200, r.get_data(as_text=True)
    data = r.get_json()
    assert data["type"] == "CON"
    assert data["message"].startswith("CON GCB Services")
    assert "1. Receipt" in data["message"]
    assert "2. Report Fraud" in data["message"]
    assert isinstance(data["latency_ms"], int)


def test_gateway_full_report_flow_creates_ussd_case(client):
    last = _walk_report_flow(client, "S2")
    assert last["type"] == "END"
    assert "Report received" in last["message"]
    assert "CASE-" in last["message"]

    assert _count_cases() == 1
    conn = db.connect()
    row = conn.execute(
        "SELECT payload_json FROM cases WHERE seeded=0"
    ).fetchone()
    conn.close()
    case = json.loads(row["payload_json"])
    assert case["source"] == "ussd"
    assert _ac(case) == "exact"
    assert case["opened_by"] == "system:ussd"
    assert len(case["edges"]) >= 1

    conn = db.connect()
    n = conn.execute("SELECT COUNT(*) c FROM holds").fetchone()["c"]
    conn.close()
    assert n == 0


def test_gateway_unregistered_sim_returns_END(client):
    r = _post_gateway(client, "S3", "", sim_id="0200000004",
                      token=_sim_token())
    assert r.status_code == 200
    data = r.get_json()
    assert data["type"] == "END"
    assert "not registered" in data["message"]


def test_gateway_unknown_sim_returns_400(client):
    r = _post_gateway(client, "S4", "", sim_id="0200000099",
                      token=_sim_token())
    assert r.status_code == 400


# ===========================================================================
# 3. /ussd/callback blueprint
# ===========================================================================
def test_callback_valid_gateway_key_returns_CON(client):
    r = client.post(
        "/ussd/callback",
        data={
            "sessionId": "X", "serviceCode": "*442#",
            "phoneNumber": "0200000001", "networkCode": "gh", "text": "",
        },
        headers={"X-Gateway-Key": os.environ["ARGUS_USSD_GATEWAY_KEY"]},
    )
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert body.startswith("CON GCB Services")
    assert "1. Receipt" in body


def test_callback_missing_gateway_key_returns_401(client):
    r = client.post("/ussd/callback", data={
        "sessionId": "X", "serviceCode": "*442#",
        "phoneNumber": "0200000001", "networkCode": "gh", "text": "",
    })
    assert r.status_code == 401


def test_callback_wrong_gateway_key_returns_401(client):
    r = client.post(
        "/ussd/callback",
        data={
            "sessionId": "X", "serviceCode": "*442#",
            "phoneNumber": "0200000001", "networkCode": "gh", "text": "",
        },
        headers={"X-Gateway-Key": "wrong-key"},
    )
    assert r.status_code == 401


def test_callback_content_type_is_text_plain(client):
    r = client.post(
        "/ussd/callback",
        data={
            "sessionId": "X", "serviceCode": "*442#",
            "phoneNumber": "0200000001", "networkCode": "gh", "text": "",
        },
        headers={"X-Gateway-Key": os.environ["ARGUS_USSD_GATEWAY_KEY"]},
    )
    assert r.status_code == 200
    assert r.mimetype == "text/plain"


# ===========================================================================
# 4. Origin check
# ===========================================================================
@pytest.mark.parametrize("origin", [
    "http://localhost:5000.evil.example",
    "http://evil.example",
    "https://127.0.0.1:5000",
    "http://127.0.0.1:9999",
])
def test_gateway_bad_origin_rejected(client, origin):
    r = _post_gateway(client, "O1", "", token=_sim_token(), origin=origin)
    assert r.status_code == 403, (origin, r.status_code)


@pytest.mark.parametrize("origin", [
    "http://localhost:5000",
    "http://127.0.0.1:5000",
])
def test_gateway_good_origin_allowed(client, origin):
    r = _post_gateway(client, "O2", "", token=_sim_token(), origin=origin)
    assert r.status_code == 200, (origin, r.get_data(as_text=True))


def test_gateway_missing_origin_allowed_when_token_ok(client):
    r = _post_gateway(client, "O3", "", token=_sim_token(), origin=None)
    assert r.status_code == 200


# ===========================================================================
# 5. Sim token check
# ===========================================================================
def test_gateway_missing_token_rejected(client):
    r = client.post(
        "/ussd-sim/gateway",
        json={"sim_id": "0200000001", "session_id": "T1",
              "service_code": "*442#", "text": ""},
        headers={"Origin": "http://127.0.0.1:5000"},
    )
    assert r.status_code == 403


def test_gateway_wrong_token_rejected(client):
    r = _post_gateway(client, "T2", "", token="bogus")
    assert r.status_code == 403


# ===========================================================================
# 6. /ussd-sim/_debug gating
# ===========================================================================
def test_debug_endpoint_404_when_flag_off(client, monkeypatch):
    monkeypatch.setattr(argus_app, "USSD_DEBUG_ENABLED", False)
    r = client.get("/ussd-sim/_debug")
    assert r.status_code == 404


def test_debug_endpoint_ok_when_flag_on(client, monkeypatch):
    monkeypatch.setattr(argus_app, "USSD_DEBUG_ENABLED", True)
    r = client.get("/ussd-sim/_debug")
    assert r.status_code == 200
    data = r.get_json()
    assert "sim_token" in data
    assert "host_url" in data
    assert "expected_origin_prefixes" in data


# ===========================================================================
# 7. Safety net
# ===========================================================================
def test_gateway_safety_net_nested_tuple(client, monkeypatch, caplog):
    caplog.set_level(logging.ERROR, logger="app")
    monkeypatch.setattr(
        ussd_handler, "handle_callback",
        lambda form: (("CON oops", 200), 200),
    )
    r = _post_gateway(client, "N1", "", token=_sim_token())
    assert r.status_code == 200, r.get_data(as_text=True)
    data = r.get_json()
    assert data["type"] == "END"
    assert data["message"].startswith("END Service temporarily unavailable.")
    joined = " ".join(rec.getMessage() for rec in caplog.records)
    assert "violated contract" in joined


def test_gateway_safety_net_str_instead_of_tuple(client, monkeypatch, caplog):
    caplog.set_level(logging.ERROR, logger="app")
    monkeypatch.setattr(
        ussd_handler, "handle_callback",
        lambda form: "END not a tuple",
    )
    r = _post_gateway(client, "N2", "", token=_sim_token())
    assert r.status_code == 200
    data = r.get_json()
    assert data["type"] == "END"
    assert data["message"].startswith("END Service temporarily unavailable.")


# ===========================================================================
# 8. PIN never leaks
# ===========================================================================
def test_wrong_pin_then_right_pin_no_pin_leak(client, caplog):
    caplog.set_level(logging.DEBUG)
    s = "P1"
    _post_gateway(client, s, "2",           token=_sim_token())
    _post_gateway(client, s, "2*9999",      token=_sim_token())
    _post_gateway(client, s, "2*9999*1234", token=_sim_token())

    conn = db.connect()
    rows = conn.execute("SELECT detail FROM audit_log").fetchall()
    conn.close()
    for r in rows:
        d = r["detail"] or ""
        assert "1234" not in d, d
        assert "9999" not in d, d

    for rec in caplog.records:
        m = rec.getMessage()
        assert "1234" not in m, m
        assert "9999" not in m, m


def test_gateway_response_json_has_no_pin(client):
    s = "P2"
    _post_gateway(client, s, "2",           token=_sim_token())
    _post_gateway(client, s, "2*9999",      token=_sim_token())
    r = _post_gateway(client, s, "2*9999*1234", token=_sim_token())
    raw = r.get_data(as_text=True)
    assert "1234" not in raw, raw
    assert "9999" not in raw, raw


# ===========================================================================
# 9. Response envelope
# ===========================================================================
def test_gateway_response_envelope(client):
    r = _post_gateway(client, "E1", "", token=_sim_token())
    data = r.get_json()
    assert set(["type", "message", "latency_ms", "log"]).issubset(data.keys())
    assert data["type"] in ("CON", "END")
    assert data["message"].startswith(("CON ", "END "))
    assert isinstance(data["latency_ms"], int)
    assert isinstance(data["log"], list)


def test_gateway_response_within_ussd_max_chars(client):
    s = "L1"
    for t in ["", "2", "2*1234", "2*1234*2061010000001",
              "2*1234*2061010000001*4800",
              "2*1234*2061010000001*4800*1"]:
        r = _post_gateway(client, s, t, token=_sim_token())
        msg = r.get_json()["message"]
        assert len(msg) <= 182, (t, len(msg), msg)
        assert all(ord(c) < 128 for c in msg), (t, msg)


# ===========================================================================
# 10. Duplicate report — same session, then a NEW session with same data
# ===========================================================================
def test_gateway_duplicate_report(client):
    first = _walk_report_flow(client, "D1")
    ref_first = first["message"].split("Ref: ")[1].split(".")[0]

    second = _walk_report_flow(client, "D2")
    ref_second = second["message"].split("Ref: ")[1].split(".")[0]

    assert ref_first == ref_second
    assert _count_cases() == 1


# ===========================================================================
# 11. Hourly report limit
# ===========================================================================
def test_gateway_hourly_report_limit(client):
    conn = db.connect()
    for i in range(3):
        db.audit(conn, "system:ussd", "system", "ussd_report_received",
                 case_id=f"CASE-90{i:02d}", account_id="2061010000001",
                 detail=f"phone=020***0001 amount=1{i}.00 check=exact")
    conn.commit()
    conn.close()

    last = _walk_report_flow(client, "R1")
    assert last["type"] == "END"
    assert "Too many requests" in last["message"]


# ===========================================================================
# 12. Session expiry
# ===========================================================================
def test_gateway_session_expiry(client):
    s = "X1"
    _post_gateway(client, s, "1", token=_sim_token())

    st = ussd_state.get(s)
    assert st is not None
    # Rewind last_seen IN PLACE. Do not call state.put(): it resets last_seen.
    st["last_seen"] -= (argus_app.USSD_SESSION_TTL_SECONDS + 1)

    r = _post_gateway(client, s, "1*1234", token=_sim_token())
    data = r.get_json()
    assert data["type"] == "END"
    assert ("Invalid request" in data["message"]
            or "expired" in data["message"].lower())
