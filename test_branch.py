"""
Branch Desk tests: name check, submission, scoping, rate limit, notifier.
"""
import json
import os
import tempfile
from datetime import datetime, timedelta

import pytest

FIXED = datetime.now().replace(microsecond=0) - timedelta(minutes=44)
os.environ["ARGUS_FIXED_NOW"] = FIXED.isoformat()
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("ARGUS_DEMO_MODE", "1")

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["ARGUS_DB"] = _tmp.name

import db
import auth
import app as argus_app
from names import compare_names


@pytest.fixture(autouse=True)
def fresh_db():
    if os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    db.init_db()
    yield


@pytest.fixture
def client():
    argus_app.app.config["TESTING"] = True
    with argus_app.app.test_client() as c:
        yield c


def _login(client, username, password="Argus#Demo2026"):
    r = client.post("/api/auth/login",
                    json={"username": username, "password": password})
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()["csrf_token"]


# ---------------------------------------------------------------------------
# compare_names
# ---------------------------------------------------------------------------
def test_compare_names_reorder():
    assert compare_names("Boateng Ama", "Ama Boateng") == "match"


def test_compare_names_initial():
    assert compare_names("A. Boateng", "Ama Boateng") == "match"


def test_compare_names_typo():
    assert compare_names("ISAAC OWSUSU", "Isaac Owusu") == "match"


def test_compare_names_partial():
    assert compare_names("Ama", "Ama Boateng") == "partial"


def test_compare_names_mismatch():
    assert compare_names("Kofi Mensah", "Ama Boateng") == "mismatch"


# ---------------------------------------------------------------------------
# Submit
# ---------------------------------------------------------------------------
def test_officer_submits_ama_4800(client):
    csrf = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
        "reported_amount": "4800",
        "id_verified": True,
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 201, r.get_data(as_text=True)
    body = r.get_json()
    assert body["reference"].startswith("CASE-")
    assert body["amount_check"]["status"] == "exact"

    # A case exists with source "branch" and reporting_branch_code 206
    conn = db.connect()
    row = conn.execute(
        "SELECT source, reporting_branch, payload_json FROM cases WHERE case_id=?",
        (body["reference"],),
    ).fetchone()
    conn.close()
    assert row["source"] == "branch"
    assert row["reporting_branch"] == "206"
    p = json.loads(row["payload_json"])
    assert p["branch_report"]["reporting_branch_code"] == "206"
    assert p["branch_report"]["submitted_by"] == "officer.nkawkaw"
    assert p["branch_report"]["name_check_status"] == "match"
    assert p["branch_report"]["id_verified"] is True
    assert len(p["edges"]) >= 1


def test_name_mismatch_requires_ack(client):
    csrf = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Mensah",
        "reported_amount": "4800",
        "id_verified": True,
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 422

    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Mensah",
        "reported_amount": "4800",
        "id_verified": True,
        "name_check_ack": True,
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 201, r.get_data(as_text=True)


def test_id_verified_required(client):
    csrf = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
        "reported_amount": "4800",
        "id_verified": False,
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 422


def test_bad_name_chars(client):
    csrf = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "<script>",
        "reported_amount": "4800",
        "id_verified": True,
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 422


def test_bad_phone(client):
    csrf = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
        "reported_amount": "4800",
        "id_verified": True,
        "customer_phone": "555",
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 422


def test_audit_has_no_name_or_phone(client):
    csrf = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
        "reported_amount": "4800",
        "id_verified": True,
        "customer_phone": "0201111111",
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 201
    conn = db.connect()
    rows = conn.execute(
        "SELECT detail FROM audit_log WHERE action='branch_report_submitted'"
    ).fetchall()
    conn.close()
    for r in rows:
        d = r["detail"] or ""
        assert "Ama" not in d and "Boateng" not in d
        assert "0201111111" not in d


# ---------------------------------------------------------------------------
# Scoping
# ---------------------------------------------------------------------------
def test_branch_scoping(client):
    # Nkawkaw officer submits
    csrf_206 = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
        "reported_amount": "4800",
        "id_verified": True,
    }, headers={"X-CSRF-Token": csrf_206})
    assert r.status_code == 201
    ref = r.get_json()["reference"]

    # Log out, log in as a Koforidua officer
    client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_206})
    csrf_201 = _login(client, "officer.koforidua")

    # The Koforidua officer cannot see the Nkawkaw report — 404, not 403
    r = client.get(f"/api/branch/reports/{ref}")
    assert r.status_code == 404

    # And it's not in their list
    r = client.get("/api/branch/reports")
    assert r.status_code == 200
    refs = [it["reference"] for it in r.get_json()["items"]]
    assert ref not in refs


def test_manager_sees_officer_report(client):
    csrf_officer = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
        "reported_amount": "4800",
        "id_verified": True,
    }, headers={"X-CSRF-Token": csrf_officer})
    assert r.status_code == 201
    ref = r.get_json()["reference"]

    client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_officer})
    _login(client, "manager.nkawkaw")

    r = client.get(f"/api/branch/reports/{ref}")
    assert r.status_code == 200
    body = r.get_json()
    assert body["reference"] == ref


# ---------------------------------------------------------------------------
# Role denials
# ---------------------------------------------------------------------------
def test_branch_role_denied_on_staff_endpoints(client):
    csrf = _login(client, "officer.nkawkaw")
    for path in ["/api/trace", "/api/cases", "/api/cases/CASE-0001",
                 "/api/holds", "/api/approvals", "/api/dashboard/summary",
                 "/api/stats", "/api/audit", "/api/cases/new"]:
        method = "POST" if path == "/api/trace" else "GET"
        if method == "POST":
            r = client.post(path, json={}, headers={"X-CSRF-Token": csrf})
        else:
            r = client.get(path)
        assert r.status_code in (401, 403), (path, r.status_code)


def test_analyst_denied_on_branch_write(client):
    csrf = _login(client, "analyst1")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
        "reported_amount": "4800",
        "id_verified": True,
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403
    r = client.post("/api/branch/reports/check", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403


# ---------------------------------------------------------------------------
# Needs triage status label
# ---------------------------------------------------------------------------
def test_needs_triage_status_label(client):
    csrf = _login(client, "officer.nkawkaw")
    r = client.post("/api/branch/reports", json={
        "account_number": "2061010000001",
        "customer_name": "Ama Boateng",
        "reported_amount": "4700",
        "id_verified": True,
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 201
    body = r.get_json()
    assert body["amount_check"]["status"] == "none"
    assert "could not be matched" in body["status_label"].lower()
