"""SQLite helpers. Schema, migration, counter, audit."""
import json, os, shutil, sqlite3, threading

from config import utc_now, utc_now_iso

DB_PATH = os.environ.get("ARGUS_DB", "argus.db")
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  username TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('analyst','supervisor','auditor',
                                      'branch_officer','branch_manager')),
  branch_code TEXT,
  password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
  case_id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  opened_at TEXT NOT NULL,
  closed_at TEXT,
  victim_account TEXT NOT NULL,
  branch_code TEXT NOT NULL,
  seeded INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'staff',
  reporting_branch TEXT,
  payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cases_status ON cases(status);
CREATE INDEX IF NOT EXISTS idx_cases_opened ON cases(opened_at);
CREATE INDEX IF NOT EXISTS idx_cases_source ON cases(source);
CREATE INDEX IF NOT EXISTS idx_cases_reporting ON cases(reporting_branch, opened_at);
CREATE TABLE IF NOT EXISTS holds (
  account_id TEXT NOT NULL,
  case_id TEXT NOT NULL,
  hold_amount REAL NOT NULL,
  type TEXT NOT NULL DEFAULT 'freeze',
  status TEXT NOT NULL DEFAULT 'requested',
  requested_by TEXT,
  requested_at TEXT,
  approved_by TEXT,
  approved_at TEXT,
  lifted_by TEXT,
  lifted_at TEXT,
  lift_reason TEXT,
  reason TEXT,
  PRIMARY KEY (account_id, case_id)
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  username TEXT,
  role TEXT,
  action TEXT NOT NULL,
  case_id TEXT,
  account_id TEXT,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);
CREATE TABLE IF NOT EXISTS counters (
  name TEXT PRIMARY KEY,
  value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS blacklist_registry (
  ghana_card TEXT PRIMARY KEY,
  account_ids TEXT NOT NULL,
  case_ids TEXT NOT NULL,
  first_flagged_at TEXT NOT NULL,
  last_flagged_at TEXT NOT NULL,
  total_flagged_amount REAL NOT NULL DEFAULT 0,
  reasons TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active'
);
CREATE INDEX IF NOT EXISTS idx_blacklist_status ON blacklist_registry(status);

CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  recipient_username TEXT,
  recipient_role TEXT,
  actor_username TEXT,
  actor_role TEXT,
  kind TEXT NOT NULL,
  case_id TEXT,
  account_id TEXT,
  message TEXT NOT NULL,
  read_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_notif_recipient ON notifications(recipient_username, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notif_role ON notifications(recipient_role, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notif_unread ON notifications(recipient_username, read_at);
"""


def connect():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def next_case_id(conn):
    conn.execute(
        "INSERT INTO counters(name, value) VALUES('case', 0) "
        "ON CONFLICT(name) DO NOTHING"
    )
    conn.execute("UPDATE counters SET value = value + 1 WHERE name='case'")
    row = conn.execute(
        "SELECT value FROM counters WHERE name='case'"
    ).fetchone()
    n = int(row["value"]) if row else 1
    return f"CASE-{n:04d}" if n < 10000 else f"CASE-{n}"


def peek_case_counter(conn) -> int:
    row = conn.execute(
        "SELECT value FROM counters WHERE name='case'"
    ).fetchone()
    return int(row["value"]) if row else 0


def create_case(conn, case):
    payload = json.dumps(case)
    conn.execute(
        "INSERT INTO cases "
        "(case_id, status, opened_at, closed_at, victim_account, branch_code,"
        " seeded, source, reporting_branch, payload_json) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            case["case_id"],
            case["status"],
            case["opened_at"],
            case.get("closed_at"),
            case["victim"]["account_id"],
            case["victim"]["account_id"][:3],
            int(case.get("seeded", False)),
            case.get("source", "staff"),
            _reporting_branch(case),
            payload,
        ),
    )


def save_case(conn, case):
    payload = json.dumps(case)
    conn.execute(
        "INSERT OR REPLACE INTO cases "
        "(case_id, status, opened_at, closed_at, victim_account, branch_code,"
        " seeded, source, reporting_branch, payload_json) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            case["case_id"],
            case["status"],
            case["opened_at"],
            case.get("closed_at"),
            case["victim"]["account_id"],
            case["victim"]["account_id"][:3],
            int(case.get("seeded", False)),
            case.get("source", "staff"),
            _reporting_branch(case),
            payload,
        ),
    )


def _reporting_branch(case):
    br = case.get("branch_report") or {}
    return br.get("reporting_branch_code")


def load_case(conn, case_id):
    row = conn.execute(
        "SELECT payload_json FROM cases WHERE case_id=?", (case_id,)
    ).fetchone()
    return json.loads(row["payload_json"]) if row else None


def audit(conn, username, role, action, case_id=None, account_id=None, detail=None):
    conn.execute(
        "INSERT INTO audit_log (ts, username, role, action, case_id, account_id, detail)"
        " VALUES (?,?,?,?,?,?,?)",
        (utc_now_iso(), username, role, action, case_id, account_id, detail)
    )


def audit_branch_report(conn, username, role, case_id, account_id,
                        reported_amount, amount_check_status,
                        name_check_status):
    from constants import mask_account
    conn.execute(
        "INSERT INTO audit_log (ts, username, role, action, case_id,"
        " account_id, detail) VALUES (?,?,?,?,?,?,?)",
        (utc_now_iso(),
         username, role, "branch_report_submitted", case_id, account_id,
         (f"reported={reported_amount} "
          f"amount_check={amount_check_status} "
          f"name_check={name_check_status} "
          f"account={mask_account(account_id)}"))
    )


def _table_columns(conn, table):
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r["name"] for r in rows}


def _column_exists(conn, table, column):
    return column in _table_columns(conn, table)


def migrate(conn):
    if not _column_exists(conn, "cases", "source"):
        _backup_once()
        _rebuild_users_if_needed(conn)
        _add_cases_columns(conn)
        _backfill_cases_columns(conn)
        _create_counters_from_existing(conn)
        _normalise_legacy_payloads(conn)
        conn.commit()
    else:
        _rebuild_users_if_needed(conn)
        _add_cases_columns(conn)
        _backfill_cases_columns(conn)
        _create_counters_from_existing(conn)
        conn.commit()

    # Ensure notifications table exists
    cols = _table_columns(conn, "notifications")
    if not cols:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS notifications (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              created_at TEXT NOT NULL,
              recipient_username TEXT,
              recipient_role TEXT,
              actor_username TEXT,
              actor_role TEXT,
              kind TEXT NOT NULL,
              case_id TEXT,
              account_id TEXT,
              message TEXT NOT NULL,
              read_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_notif_recipient ON notifications(recipient_username, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_notif_role ON notifications(recipient_role, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_notif_unread ON notifications(recipient_username, read_at);
        """)
        conn.commit()


def _backup_once():
    if not os.path.exists(DB_PATH):
        return
    ts = utc_now().strftime("%Y%m%dT%H%M%SZ")
    dst = f"{DB_PATH}.bak-{ts}"
    if not os.path.exists(dst):
        shutil.copyfile(DB_PATH, dst)


def _rebuild_users_if_needed(conn):
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if not sql:
        return
    ddl = sql["sql"] or ""
    if "branch_officer" in ddl and "branch_code" in ddl:
        return
    conn.execute("ALTER TABLE users RENAME TO users_old")
    conn.execute("""
        CREATE TABLE users (
          username TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          role TEXT NOT NULL CHECK (role IN ('analyst','supervisor','auditor',
                                              'branch_officer','branch_manager')),
          branch_code TEXT,
          password_hash TEXT NOT NULL
        )
    """)
    rows = conn.execute("SELECT * FROM users_old").fetchall()
    for r in rows:
        conn.execute(
            "INSERT INTO users (username, name, role, branch_code, password_hash)"
            " VALUES (?,?,?,?,?)",
            (r["username"], r["name"], r["role"],
             r["branch_code"] if "branch_code" in r.keys() else None,
             r["password_hash"])
        )
    conn.execute("DROP TABLE users_old")


def _add_cases_columns(conn):
    if not _column_exists(conn, "cases", "source"):
        conn.execute("ALTER TABLE cases ADD COLUMN source TEXT NOT NULL DEFAULT 'staff'")
    if not _column_exists(conn, "cases", "reporting_branch"):
        conn.execute("ALTER TABLE cases ADD COLUMN reporting_branch TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cases_source ON cases(source)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_cases_reporting "
        "ON cases(reporting_branch, opened_at)"
    )


def _backfill_cases_columns(conn):
    rows = conn.execute(
        "SELECT case_id, payload_json, source, reporting_branch FROM cases"
    ).fetchall()
    for r in rows:
        p = json.loads(r["payload_json"])
        src = r["source"] or p.get("source") or "staff"
        br = r["reporting_branch"]
        if not br:
            br = (p.get("branch_report") or {}).get("reporting_branch_code")
        conn.execute(
            "UPDATE cases SET source=?, reporting_branch=? WHERE case_id=?",
            (src, br, r["case_id"])
        )


def _create_counters_from_existing(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS counters ("
        "  name TEXT PRIMARY KEY,"
        "  value INTEGER NOT NULL"
        ")"
    )
    row = conn.execute("SELECT value FROM counters WHERE name='case'").fetchone()
    if row:
        return
    rows = conn.execute("SELECT case_id FROM cases").fetchall()
    highest = 0
    for r in rows:
        try:
            n = int(r["case_id"].split("-")[1])
            highest = max(highest, n)
        except (ValueError, IndexError):
            continue
    conn.execute(
        "INSERT INTO counters(name, value) VALUES('case', ?)", (highest,)
    )


def _normalise_legacy_payloads(conn):
    rows = conn.execute("SELECT case_id, payload_json FROM cases").fetchall()
    for r in rows:
        p = json.loads(r["payload_json"])
        _normalise_display_numbers(p)
        _normalise_amount_check(p)
        conn.execute(
            "UPDATE cases SET payload_json=? WHERE case_id=?",
            (json.dumps(p), r["case_id"])
        )


def _normalise_display_numbers(case):
    victim = case.get("victim") or {}
    if "account_id" in victim:
        victim["display_number"] = victim["account_id"]
    for n in case.get("nodes", []) or []:
        if "account_id" in n:
            n["display_number"] = n["account_id"]
    for t in case.get("candidate_transfers", []) or []:
        if t.get("to"):
            t.setdefault("to_name", t["to"])


def _normalise_amount_check(case):
    ac = case.get("amount_check")
    if isinstance(ac, str):
        case["amount_check"] = {
            "status": ac,
            "reported_amount": case.get("reported_amount"),
            "tx_ids": case.get("disputed_tx_ids", []) or [],
            "matched_total": None,
            "difference": None,
            "ambiguous": False,
        }


def init_db():
    with _lock:
        conn = connect()
        conn.executescript(SCHEMA)
        conn.commit()
        migrate(conn)

        if os.environ.get("ARGUS_DEMO_MODE", "1") == "1":
            try:
                import auth
                auth.ensure_demo_users(conn)
                conn.commit()
            except ImportError:
                pass
        conn.close()
