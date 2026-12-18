"""
Seed the SQLite DB with demo users and simulated historical cases.

`python seed_demo.py --reset` wipes and reseeds.

Called from the CLI. Uses db.create_case for new rows and plain-digit display
numbers. Seeds a mix of staff, USSD, and branch cases so Home and Statistics
show all three channels.
"""
import argparse, json, os, random, sys
from datetime import datetime, timedelta

import db
import auth
from config import argus_now
from constants import BRANCH_CODES

random.seed(42)

OUTCOMES = ["Funds Secured", "Partially Secured", "Unrecovered", "False Alarm"]
# 6 staff, 6 USSD, 6 branch — 18 total.
SOURCE_PLAN = ["staff"] * 6 + ["ussd"] * 6 + ["branch"] * 6

# Which branch each branch-source case is reported from.
BRANCH_SOURCE_BRANCHES = ["206", "206", "206", "201", "201", "201"]

# Which demo officer "submitted" each branch-source case.
BRANCH_SOURCE_OFFICERS = [
    ("officer.nkawkaw", "Kwabena Officer", "branch_officer"),
    ("manager.nkawkaw", "Akua Manager",    "branch_manager"),
    ("officer.nkawkaw", "Kwabena Officer", "branch_officer"),
    ("officer.koforidua", "Yaa Officer",   "branch_officer"),
    ("officer.koforidua", "Yaa Officer",   "branch_officer"),
    ("officer.koforidua", "Yaa Officer",   "branch_officer"),
]


def _iso(dt):
    return dt.replace(microsecond=0).isoformat()


def make_seeded_case(n, now, source):
    opened = now - timedelta(days=random.uniform(1, 75),
                             minutes=random.randint(0, 1439))
    branch_code = random.choice(list(BRANCH_CODES.keys()))
    disputed = round(random.uniform(300, 15000), 2)
    held = round(disputed * random.uniform(0.0, 0.9), 2)
    exited = round(disputed - held, 2)
    secured = round(held * random.uniform(0.0, 1.0), 2)
    status = "Closed" if random.random() < 0.72 else "Open"
    outcome = None
    closed_at = None
    if status == "Closed":
        outcome = random.choice(OUTCOMES)
        closed_at = _iso(opened + timedelta(days=random.uniform(0.5, 10)))

    victim_id = f"{branch_code}101{1000000 + n:07d}"
    hop1_id = f"{random.choice(list(BRANCH_CODES))}101{2000000 + n:07d}"
    hop2_id = f"{random.choice(list(BRANCH_CODES))}141{3000000 + n:07d}"
    nodes = [
        {"account_id": victim_id, "display_number": victim_id,
         "name": f"Victim {n}", "account_type": "personal",
         "branch_name": BRANCH_CODES.get(branch_code),
         "hop": 0, "risk_level": "VICTIM", "legitimate_business": False,
         "is_boundary": False, "boundary_type": None, "boundary_label": None,
         "inflow_traced": 0.0, "outflow_traced": disputed, "estimated_held": 0.0,
         "rules": [], "freeze_status": "none", "freeze": None,
         "priority_rank": None, "recommendation_reason": None, "allowed_actions": []},
        {"account_id": hop1_id, "display_number": hop1_id,
         "name": f"Accountant {n}", "account_type": "personal",
         "branch_name": BRANCH_CODES.get(hop1_id[:3]),
         "hop": 1, "risk_level": "HIGH" if held > 0 else "NONE",
         "legitimate_business": False, "is_boundary": False, "boundary_type": None,
         "boundary_label": None, "inflow_traced": disputed, "outflow_traced": exited,
         "estimated_held": held,
         "rules": [{"label": "Rapid Cash-Out", "reason": "Funds moved quickly."}],
         "freeze_status": "frozen" if secured > 0 else "none",
         "freeze": ({"hold_amount": secured, "type": "freeze",
                     "requested_by": "analyst1",
                     "requested_at": _iso(opened + timedelta(minutes=5)),
                     "decided_by": "supervisor1",
                     "decided_at": _iso(opened + timedelta(minutes=10)),
                     "reason": None} if secured > 0 else None),
         "priority_rank": 1, "recommendation_reason": None, "allowed_actions": []},
        {"account_id": hop2_id, "display_number": hop2_id,
         "name": f"Business {n}", "account_type": "business",
         "branch_name": BRANCH_CODES.get(hop2_id[:3]),
         "hop": 2, "risk_level": "SUPPRESSED", "legitimate_business": True,
         "is_boundary": False, "boundary_type": None, "boundary_label": None,
         "inflow_traced": exited, "outflow_traced": 0.0, "estimated_held": exited,
         "rules": [], "freeze_status": "none", "freeze": None,
         "priority_rank": None, "recommendation_reason": None, "allowed_actions": []},
    ]
    first_transfer = opened + timedelta(minutes=2)
    minutes_to_first_freeze = random.randint(8, 240) if secured > 0 else None
    summary = {
        "disputed_amount": disputed, "held_in_gcb": held,
        "freezable_amount": held, "escalation_only_amount": exited,
        "secured_amount": secured, "exited_gcb": exited,
        "minutes_since_first_transfer": int((now - first_transfer).total_seconds() // 60),
        "minutes_to_first_freeze": minutes_to_first_freeze,
    }

    # A sensible amount_check object per source.
    if source == "ussd":
        # USSD cases are reported with a specific amount; assume it matched.
        ac_status = random.choice(["exact", "combination", "exact"])
        ac = {
            "status": ac_status,
            "reported_amount": disputed,
            "tx_ids": [],
            "matched_total": disputed,
            "difference": 0.0,
            "ambiguous": False,
        }
    elif source == "branch":
        ac_status = random.choice(["exact", "none", "exact"])
        ac = {
            "status": ac_status,
            "reported_amount": disputed,
            "tx_ids": [],
            "matched_total": disputed if ac_status == "exact" else 0.0,
            "difference": 0.0 if ac_status == "exact" else disputed,
            "ambiguous": False,
        }
    else:
        ac = {
            "status": "exact",
            "reported_amount": disputed,
            "tx_ids": [],
            "matched_total": disputed,
            "difference": 0.0,
            "ambiguous": False,
        }

    needs_triage = (source == "branch" and ac_status == "none")
    effective_status = "Needs triage" if needs_triage else status
    effective_outcome = None if needs_triage else outcome
    effective_closed_at = None if needs_triage else closed_at

    case = {
        "case_id": f"CASE-{n:04d}",
        "status": effective_status,
        "opened_at": _iso(opened),
        "opened_by": "analyst1",
        "closed_at": effective_closed_at,
        "closed_by": "supervisor1" if effective_status == "Closed" else None,
        "outcome": effective_outcome,
        "close_note": "Seeded demo case." if effective_status == "Closed" else None,
        "seeded": True,
        "source": source,
        "reported_amount": disputed,
        "amount_check": ac,
        "needs_triage": needs_triage,
        "victim": {"account_id": victim_id, "display_number": victim_id,
                   "name": f"Victim {n}", "branch_name": BRANCH_CODES.get(branch_code),
                   "class_name": "Savings"},
        "as_of": _iso(opened), "lookback_hours": 72,
        "candidate_transfers": [], "disputed_tx_ids": [],
        "nodes": nodes, "edges": [], "summary": summary,
        "timeline": [{"ts": _iso(opened), "event": "Case opened (seeded)",
                      "by": "analyst1", "role": "analyst"}],
        "permissions": {"can_retrace": False, "can_close": False},
    }

    if source == "ussd":
        case["reporter_phone_masked"] = "020***0001"
        case["channel_service_code"] = "*442#"

    if source == "branch":
        # Attach the branch_report block. The reporting branch is drawn from
        # the pre-populated list so the Branch Desk scoping demo has data.
        bc = BRANCH_SOURCE_BRANCHES[(n - 1) % len(BRANCH_SOURCE_BRANCHES)]
        officer, name, role = BRANCH_SOURCE_OFFICERS[(n - 1) % len(BRANCH_SOURCE_OFFICERS)]
        case["branch_report"] = {
            "reporting_branch_code": bc,
            "reporting_branch_name": BRANCH_CODES.get(bc),
            "submitted_by": officer,
            "submitted_by_name": name,
            "submitted_by_role": role,
            "customer_name_given": f"Customer {n}",
            "customer_phone_masked": "020***0001",
            "name_check_status": "match",
            "name_check_ack": True,
            "id_verified": True,
        }
        case["timeline"].insert(0, {
            "ts": _iso(opened),
            "event": f"Reported at {BRANCH_CODES.get(bc)} branch by {officer} ({role})",
            "by": officer, "role": role,
        })

    return case


def seed(reset=False):
    if reset and os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    db.init_db()
    conn = db.connect()
    auth.ensure_demo_users(conn)
    now = argus_now()

    existing = conn.execute("SELECT COUNT(*) c FROM cases WHERE seeded=1").fetchone()["c"]
    if existing == 0:
        plan = SOURCE_PLAN[:]
        random.shuffle(plan)
        for n in range(1, 19):
            case = make_seeded_case(n, now, source=plan[n - 1])
            db.create_case(conn, case)
            for node in case["nodes"]:
                if node.get("freeze"):
                    conn.execute(
                        "INSERT OR REPLACE INTO holds "
                        "(account_id, case_id, hold_amount, type, status,"
                        " requested_by, requested_at, approved_by, approved_at, reason)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (node["account_id"], case["case_id"],
                         node["freeze"]["hold_amount"], "freeze", "frozen",
                         node["freeze"]["requested_by"], node["freeze"]["requested_at"],
                         node["freeze"]["decided_by"], node["freeze"]["decided_at"],
                         node["freeze"].get("reason"))
                    )
        # Advance the case counter so live creations don't collide with seeds.
        highest = 18
        conn.execute(
            "INSERT INTO counters(name, value) VALUES('case', ?) "
            "ON CONFLICT(name) DO UPDATE SET value=MAX(value, ?)",
            (highest, highest),
        )
        db.audit(conn, "system", "system", "seed", detail="18 seeded cases")
    conn.commit()
    conn.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--reset", action="store_true")
    args = p.parse_args()
    seed(reset=args.reset)
    print("Seeded argus.db.")
