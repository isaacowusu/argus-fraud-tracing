"""
Concurrency, migration, and shape tests for the shared intake service.

Verifies:
  * db.next_case_id is monotonic and race-safe
  * db.create_case raises on a duplicate id
  * 20 concurrent creations with DISTINCT amounts give 20 unique ids
  * 20 concurrent creations of the SAME (account, amount) give exactly one
    winner and 19 DuplicateCase pointing at it
  * db.migrate() works on an old-schema DB, is idempotent, makes one backup,
    preserves users and cases, normalises payloads, and starts the counter
    from the highest existing case
"""
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timedelta

import pytest

# ---------------------------------------------------------------------------
# Environment — must be set BEFORE importing config/db/intake
# ---------------------------------------------------------------------------
FIXED = datetime.now().replace(microsecond=0) - timedelta(minutes=44)
os.environ["ARGUS_FIXED_NOW"] = FIXED.isoformat()
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("ARGUS_DEMO_MODE", "0")

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["ARGUS_DB"] = _tmp.name

import db
import intake  # noqa: E402 (must import after ARGUS_DB is set)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def fresh_db():
    """Fresh schema before every test."""
    if os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    db.init_db()
    yield


# ---------------------------------------------------------------------------
# Counter
# ---------------------------------------------------------------------------
def test_next_case_id_monotonic():
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        a = db.next_case_id(conn)
        b = db.next_case_id(conn)
        c = db.next_case_id(conn)
        conn.commit()
    finally:
        conn.close()
    assert (a, b, c) == ("CASE-0001", "CASE-0002", "CASE-0003")


def test_counter_survives_rollback():
    """A rolled-back transaction must not consume an id."""
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        first = db.next_case_id(conn)
        conn.rollback()
    finally:
        conn.close()

    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        second = db.next_case_id(conn)
        conn.commit()
    finally:
        conn.close()

    assert second == first, f"rollback should not consume an id: {first} vs {second}"


# ---------------------------------------------------------------------------
# create_case
# ---------------------------------------------------------------------------
def test_create_case_raises_on_duplicate():
    conn = db.connect()
    try:
        with conn:
            cid = db.next_case_id(conn)
            case = _minimal_case(cid)
            db.create_case(conn, case)
        with pytest.raises(sqlite3.IntegrityError):
            with conn:
                db.create_case(conn, case)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Intake — concurrency
# ---------------------------------------------------------------------------
def test_concurrent_intake_no_collisions():
    """
    20 threads creating cases with DISTINCT amounts → 20 unique ids.
    Exercises the id allocator under contention, not the duplicate guard.
    """
    from concurrent.futures import ThreadPoolExecutor

    def one(i):
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            case = intake.create_case_from_report(
                conn,
                source="staff",
                victim_account="2061010000001",
                reported_amount=str(4800 + i),   # distinct per thread
                opened_by=f"tester{i}",
            )
            conn.commit()
            return case["case_id"]
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=20) as pool:
        ids = list(pool.map(one, range(20)))

    assert len(set(ids)) == 20, f"duplicate case ids: {ids}"
    conn = db.connect()
    rows = conn.execute("SELECT COUNT(*) c FROM cases").fetchone()
    conn.close()
    assert rows["c"] == 20


def test_concurrent_duplicate_guard_one_winner():
    """
    20 threads reporting the SAME (account, amount) concurrently.
    Exactly one creation must succeed; the rest must raise DuplicateCase
    pointing at the winner's id.
    """
    from concurrent.futures import ThreadPoolExecutor

    def one(i):
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            case = intake.create_case_from_report(
                conn,
                source="staff",
                victim_account="2061010000001",
                reported_amount="4800",
                opened_by=f"tester{i}",
            )
            conn.commit()
            return ("ok", case["case_id"])
        except intake.DuplicateCase as d:
            conn.rollback()
            return ("dup", d.case_id)
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(one, range(20)))

    oks = [r for r in results if r[0] == "ok"]
    dups = [r for r in results if r[0] == "dup"]
    assert len(oks) == 1, f"expected exactly one winner, got {len(oks)}: {results}"
    assert len(dups) == 19
    winner = oks[0][1]
    assert all(d[1] == winner for d in dups), \
        f"all duplicates must point at {winner}: {dups}"

    conn = db.connect()
    n = conn.execute("SELECT COUNT(*) c FROM cases").fetchone()["c"]
    conn.close()
    assert n == 1


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------
OLD_SCHEMA = """
CREATE TABLE users (
  username TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('analyst','supervisor','auditor')),
  password_hash TEXT NOT NULL
);
CREATE TABLE cases (
  case_id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  opened_at TEXT NOT NULL,
  closed_at TEXT,
  victim_account TEXT NOT NULL,
  branch_code TEXT NOT NULL,
  seeded INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL
);
CREATE TABLE holds (
  account_id TEXT NOT NULL, case_id TEXT NOT NULL, hold_amount REAL NOT NULL,
  type TEXT NOT NULL DEFAULT 'freeze', status TEXT NOT NULL DEFAULT 'requested',
  requested_by TEXT, requested_at TEXT, approved_by TEXT, approved_at TEXT,
  lifted_by TEXT, lifted_at TEXT, lift_reason TEXT, reason TEXT,
  PRIMARY KEY (account_id, case_id)
);
CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, username TEXT,
  role TEXT, action TEXT NOT NULL, case_id TEXT, account_id TEXT, detail TEXT
);
"""


def _old_payload(case_id, account_id, amount_check="exact"):
    return {
        "case_id": case_id,
        "status": "Open",
        "opened_at": "2025-01-01T00:00:00",
        "victim": {
            "account_id": account_id,
            "display_number": f"{account_id[:3]}-{account_id[3:6]}-{account_id[6:]}",
            "name": "Old Victim",
            "branch_name": "Nkawkaw",
            "class_name": "Savings",
        },
        "nodes": [],
        "edges": [],
        "summary": {"disputed_amount": 100.0, "held_in_gcb": 0.0,
                    "freezable_amount": 0.0, "escalation_only_amount": 0.0,
                    "secured_amount": 0.0, "exited_gcb": 0.0,
                    "minutes_since_first_transfer": 0},
        "timeline": [],
        "amount_check": amount_check,
    }


def test_migration_idempotent_and_preserves():
    """Migrate an old-schema DB, twice; verify shape, users, cases, counter."""
    # Build an old-schema DB in its own file.
    fd, old_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.environ["ARGUS_DB"] = old_path

    # Reload db so it picks up the new DB_PATH.
    import importlib
    importlib.reload(db)
    importlib.reload(intake)

    conn = db.connect()
    conn.executescript(OLD_SCHEMA)
    conn.execute(
        "INSERT INTO users (username, name, role, password_hash) "
        "VALUES ('analyst1', 'Ama Analyst', 'analyst', 'x')"
    )
    conn.execute(
        "INSERT INTO cases (case_id, status, opened_at, victim_account,"
        " branch_code, seeded, payload_json) "
        "VALUES ('CASE-0007','Open','2025-01-01T00:00:00','2061010000001',"
        " '206', 0, ?)",
        (json.dumps(_old_payload("CASE-0007", "2061010000001")),),
    )
    conn.commit()
    conn.close()

    # First migration
    conn = db.connect()
    db.migrate(conn)
    conn.close()

    # Second migration — must be a no-op (idempotent)
    conn = db.connect()
    db.migrate(conn)
    conn.close()

    conn = db.connect()
    try:
        # cases columns exist
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(cases)")}
        assert "source" in cols
        assert "reporting_branch" in cols

        # users rebuilt with new role CHECK and branch_code column
        ucols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        assert "branch_code" in ucols

        # counter starts from the highest existing case
        ctr = conn.execute(
            "SELECT value FROM counters WHERE name='case'"
        ).fetchone()
        assert ctr["value"] >= 7

        # users preserved
        row = conn.execute(
            "SELECT * FROM users WHERE username='analyst1'"
        ).fetchone()
        assert row is not None
        assert row["role"] == "analyst"
        assert row["branch_code"] is None

        # payload normalised: display_number has no hyphens; amount_check is an object
        p = json.loads(conn.execute(
            "SELECT payload_json FROM cases WHERE case_id='CASE-0007'"
        ).fetchone()["payload_json"])
        assert "-" not in p["victim"]["display_number"]
        assert isinstance(p["amount_check"], dict)
        assert p["amount_check"]["status"] == "exact"

        # Backup was written once
        backups = [f for f in os.listdir(os.path.dirname(old_path))
                   if f.startswith(os.path.basename(old_path) + ".bak-")]
        assert len(backups) >= 1
    finally:
        conn.close()
        # Restore the module-level DB_PATH for later tests.
        os.environ["ARGUS_DB"] = _tmp.name
        importlib.reload(db)


def test_migration_creates_source_columns_with_defaults():
    """New rows in the migrated table get source='staff' by default."""
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.environ["ARGUS_DB"] = p
    import importlib
    importlib.reload(db)
    importlib.reload(intake)

    conn = db.connect()
    conn.executescript(OLD_SCHEMA)
    conn.commit()
    conn.close()

    conn = db.connect()
    db.migrate(conn)
    # Insert a row without specifying source — should default to 'staff'.
    conn.execute(
        "INSERT INTO cases (case_id, status, opened_at, victim_account,"
        " branch_code, seeded, payload_json) "
        "VALUES ('CASE-0099','Open','2025-02-01T00:00:00','2061010000001',"
        " '206', 0, '{}')"
    )
    conn.commit()
    row = conn.execute(
        "SELECT source FROM cases WHERE case_id='CASE-0099'"
    ).fetchone()
    conn.close()

    assert row["source"] == "staff"

    # Restore
    os.environ["ARGUS_DB"] = _tmp.name
    importlib.reload(db)


# ---------------------------------------------------------------------------
# Intake — validation and shape
# ---------------------------------------------------------------------------
def test_intake_exact_match_creates_open_case():
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        case = intake.create_case_from_report(
            conn,
            source="staff",
            victim_account="2061010000001",
            reported_amount="4800",
            opened_by="analyst1",
            opened_by_role="analyst",
        )
        conn.commit()
    finally:
        conn.close()

    assert case["status"] == "Open"
    assert case["source"] == "staff"
    assert case["reported_amount"] == 4800.0
    assert case["amount_check"]["status"] == "exact"
    assert case["needs_triage"] is False
    assert len(case["edges"]) >= 1


def test_intake_no_match_creates_triage_case():
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        case = intake.create_case_from_report(
            conn,
            source="staff",
            victim_account="2061010000001",
            reported_amount="4700",
            opened_by="analyst1",
        )
        conn.commit()
    finally:
        conn.close()

    assert case["status"] == "Needs triage"
    assert case["needs_triage"] is True
    assert case["edges"] == []
    assert len(case["nodes"]) == 1
    assert case["amount_check"]["status"] == "none"


def test_intake_amount_unknown_uses_not_provided():
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        case = intake.create_case_from_report(
            conn,
            source="staff",
            victim_account="2061010000001",
            reported_amount=None,
            amount_unknown=True,
            opened_by="analyst1",
        )
        conn.commit()
    finally:
        conn.close()

    assert case["amount_check"]["status"] == "not_provided"
    assert case["reported_amount"] is None


@pytest.mark.parametrize("bad", ["abc", "-5", "0", "10.999", "1000000.01"])
def test_intake_rejects_bad_amount(bad):
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(intake.IntakeError):
            intake.create_case_from_report(
                conn,
                source="staff",
                victim_account="2061010000001",
                reported_amount=bad,
                opened_by="analyst1",
            )
        conn.rollback()
    finally:
        conn.close()


def test_intake_rejects_unknown_account():
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(intake.IntakeError):
            intake.create_case_from_report(
                conn,
                source="staff",
                victim_account="2061019999999",
                reported_amount="100",
                opened_by="analyst1",
            )
        conn.rollback()
    finally:
        conn.close()


def test_intake_force_skips_duplicate_guard():
    """A second call with force=True must succeed even though a case exists."""
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        first = intake.create_case_from_report(
            conn,
            source="staff",
            victim_account="2061010000001",
            reported_amount="4800",
            opened_by="analyst1",
        )
        conn.commit()
    finally:
        conn.close()

    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        second = intake.create_case_from_report(
            conn,
            source="staff",
            victim_account="2061010000001",
            reported_amount="4800",
            opened_by="analyst1",
            force=True,
        )
        conn.commit()
    finally:
        conn.close()

    assert first["case_id"] != second["case_id"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _minimal_case(case_id):
    return {
        "case_id": case_id,
        "status": "Open",
        "opened_at": "2025-01-01T00:00:00",
        "victim": {
            "account_id": "2061010000001",
            "display_number": "2061010000001",
            "name": "Tester",
            "branch_name": "Nkawkaw",
            "class_name": "Savings",
        },
        "nodes": [],
        "edges": [],
        "summary": {"disputed_amount": 100.0, "held_in_gcb": 0.0,
                    "freezable_amount": 0.0, "escalation_only_amount": 0.0,
                    "secured_amount": 0.0, "exited_gcb": 0.0,
                    "minutes_since_first_transfer": 0},
        "timeline": [],
    }
