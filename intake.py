"""
intake.create_case_from_report — the single source of truth for opening a case.

Both the staff /api/trace route and the USSD handler and the Branch Desk route
call this. It:
    * validates the account and amount
    * matches the reported amount against the victim's outgoing transfers
    * runs the duplicate guard (unless force=True)
    * runs the trace when transfers matched, otherwise builds a needs-triage case
    * allocates the case id via db.next_case_id (inside the caller's transaction)
    * inserts the case via db.create_case (raises on duplicate)
    * sets the first timeline entry

It does NOT commit, and does NOT write audit entries — those are the caller's
job, inside the same transaction, so the audit and the case move together.
"""
import json
import logging
from decimal import Decimal
from datetime import timedelta

import db
from config import argus_now, utc_now
from constants import parse_account, branch_name, class_name
from matching import match_disputed_transfers

log = logging.getLogger(__name__)

TRACEABLE_STATUSES = ("exact", "combination", "fan_out", "manual")


class IntakeError(Exception):
    """Raised when the report cannot be turned into a case."""
    def __init__(self, message, http_status=422):
        super().__init__(message)
        self.message = message
        self.http_status = http_status


class DuplicateCase(Exception):
    """Raised when an open case already covers the same (account, amount)."""
    def __init__(self, case_id):
        super().__init__(case_id)
        self.case_id = case_id


# ---------------------------------------------------------------------------
# lookups
# ---------------------------------------------------------------------------
def _load_accounts():
    with open("data/accounts.json") as f:
        return {a["account_id"]: a for a in json.load(f)}


def stored_case_trails(conn):
    """(case_id, {account_ids}, opened_at) for every non-seeded case.
    Used by the repeat-mule rule in trace_engine."""
    rows = conn.execute(
        "SELECT case_id, opened_at, payload_json FROM cases WHERE seeded=0"
    ).fetchall()
    out = []
    for r in rows:
        try:
            p = json.loads(r["payload_json"])
        except (TypeError, ValueError):
            continue
        out.append(
            (r["case_id"], {n["account_id"] for n in p.get("nodes", [])},
             r["opened_at"])
        )
    return out


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------
def _validate_reported_amount(raw):
    """
    Returns Decimal or None. Raises IntakeError(422) on invalid input.
    Accepts str or number, at most 2 decimals, > 0, <= 1,000,000.00.
    """
    if raw is None or raw == "":
        return None
    try:
        d = Decimal(str(raw))
    except Exception:
        raise IntakeError("reported_amount must be a number")
    if d != d.quantize(Decimal("0.01")):
        raise IntakeError("reported_amount may have at most 2 decimals")
    if d <= 0:
        raise IntakeError("reported_amount must be greater than 0")
    if d > Decimal("1000000.00"):
        raise IntakeError("reported_amount must be at most 1,000,000.00")
    return d.quantize(Decimal("0.01"))


# ---------------------------------------------------------------------------
# public entry
# ---------------------------------------------------------------------------
def create_case_from_report(conn, *, source, victim_account,
                            reported_amount=None,
                            amount_unknown=False,
                            disputed_tx_ids=None,
                            opened_by,
                            opened_by_role=None,
                            extras=None,
                            as_of=None,
                            force=False):
    """
    Create a case from a report. Returns the full case dict (not committed).

    force: skip the duplicate guard. Used by retrace (which re-traces the
    same case, so its account+amount is trivially a duplicate of itself) and
    by callers that need to allocate a fresh id without tripping dedup.

    Raises IntakeError on validation failures. Raises DuplicateCase if an
    open case already exists for the same (account, amount) and force is
    not true.
    """
    source = source or "staff"
    as_of = (as_of or argus_now()).replace(microsecond=0)
    extras = dict(extras or {})

    # --- 1. validate the account ---------------------------------------
    acc_id, err = parse_account(victim_account or "")
    if err:
        raise IntakeError(err)
    accounts = _load_accounts()
    if acc_id not in accounts:
        raise IntakeError("Account not found.")

    # --- 2. validate the amount ----------------------------------------
    amount = None
    if not amount_unknown:
        amount = _validate_reported_amount(reported_amount)

    # --- 3. duplicate guard (skipped when force=True) ------------------
    if amount is not None and not force:
        dup = _find_duplicate(conn, acc_id, amount)
        if dup:
            raise DuplicateCase(dup)

    # --- 4. match ------------------------------------------------------
    # Coerce to string so pesewa comparison stays exact
    amount_str = str(amount) if amount is not None else None

    match = match_disputed_transfers(
        acc_id,
        amount_str,
        as_of=as_of,
        disputed_tx_ids=disputed_tx_ids,
    )

    log.debug("Trace requested for %s amount %s. Match status: %s",
              acc_id, amount_str, match["status"])

    # --- 5. build the case ---------------------------------------------
    case_id = db.next_case_id(conn)

    should_trace = (
        match["status"] in TRACEABLE_STATUSES
        or amount_unknown
        or bool(disputed_tx_ids)
    )

    if should_trace:
        import trace_engine
        trails = stored_case_trails(conn)
        try:
            result = trace_engine.trace_funds(
                acc_id,
                disputed_tx_ids=match["tx_ids"],
                as_of=as_of,
                stored_case_trails=trails,
            )
            # If trace returned zero nodes, fall through to triage
            if not result.get("nodes"):
                raise ValueError("Trace returned no nodes")
            case = _case_from_result(result, case_id=case_id, opened_at=as_of,
                                     opened_by=opened_by, source=source)
        except ValueError as e:
            log.debug("TRACE FAILED -> %s", e)
            case = _minimal_triage_case(acc_id, match, as_of, case_id,
                                        opened_by=opened_by, source=source)
    else:
        log.debug("Match was empty, falling back to minimal triage case.")
        case = _minimal_triage_case(acc_id, match, as_of, case_id,
                                    opened_by=opened_by, source=source)

    case["source"] = source
    case["reported_amount"] = float(amount) if amount is not None else None
    case["amount_check"] = {
        "status": match["status"],
        "reported_amount": None if match["reported_amount"] is None
                            else float(match["reported_amount"]),
        "tx_ids": list(match["tx_ids"]),
        "matched_total": None if match["matched_total"] is None
                            else float(match["matched_total"]),
        "difference": None if match["difference"] is None
                            else float(match["difference"]),
        "ambiguous": bool(match["ambiguous"]),
    }
    case["needs_triage"] = case.get("status") == "Needs triage"
    case["opened_by"] = opened_by
    if opened_by_role:
        case["opened_by_role"] = opened_by_role
    for k, v in extras.items():
        case[k] = v

    case["timeline"].insert(0, {
        "ts": as_of.isoformat(),
        "event": _open_event(source, case, match),
        "by": opened_by,
        "role": opened_by_role,
    })

    # --- 6. persist ----------------------------------------------------
    db.create_case(conn, case)
    return case


# ---------------------------------------------------------------------------
# internals
# ---------------------------------------------------------------------------
def _find_duplicate(conn, account_id, amount):
    """Same account + amount (to the pesewa) on an open case within 24h."""
    cutoff = (utc_now() - timedelta(hours=24)).replace(microsecond=0).isoformat()
    rows = conn.execute(
        "SELECT case_id, payload_json FROM cases "
        "WHERE status IN ('Open','Needs triage') AND opened_at >= ? "
        "ORDER BY opened_at DESC",
        (cutoff,),
    ).fetchall()
    target = int((Decimal(str(amount)) * 100).quantize(Decimal("1")))
    for r in rows:
        try:
            p = json.loads(r["payload_json"])
        except (TypeError, ValueError):
            continue
        v = (p.get("victim") or {}).get("account_id")
        if v != account_id:
            continue
        rep = p.get("reported_amount")
        if rep is None:
            continue
        try:
            rp = int((Decimal(str(rep)) * 100).quantize(Decimal("1")))
        except Exception:
            continue
        if rp == target:
            return r["case_id"]
    return None


def _case_from_result(result, *, case_id, opened_at, opened_by, source):
    return {
        "case_id": case_id,
        "status": "Open",
        "opened_at": opened_at.isoformat(),
        "opened_by": opened_by,
        "closed_at": None, "closed_by": None, "outcome": None, "close_note": None,
        "seeded": False,
        "source": source,
        "victim": result["victim"],
        "as_of": result["as_of"],
        "lookback_hours": result["lookback_hours"],
        "candidate_transfers": result["candidate_transfers"],
        "disputed_tx_ids": result["disputed_tx_ids"],
        "nodes": result["nodes"],
        "edges": result["edges"],
        "summary": result["summary"],
        "timeline": [],
    }


def _minimal_triage_case(account_id, match, opened_at, case_id,
                         opened_by, source):
    """The representation used when the amount could not be matched."""
    accounts = _load_accounts()
    victim = accounts.get(account_id, {})
    import trace_engine
    _, transactions, _ = trace_engine._load()
    start = opened_at - timedelta(hours=72)
    candidates = [
        t for t in transactions
        if t["from"] == account_id
        and start <= trace_engine._dt(t["timestamp"]) <= opened_at
    ]
    candidates.sort(key=lambda t: t["timestamp"], reverse=True)
    cand_view = [{
        "tx_id": t["id"], "to": t["to"],
        "to_name": accounts.get(t["to"], {}).get("name", t["to"]),
        "amount": t["amount"], "timestamp": t["timestamp"],
        "channel": t["channel"], "is_disputed": False,
    } for t in candidates]

    return {
        "case_id": case_id,
        "status": "Needs triage",
        "opened_at": opened_at.isoformat(),
        "opened_by": opened_by,
        "closed_at": None, "closed_by": None, "outcome": None, "close_note": None,
        "seeded": False,
        "source": source,
        "victim": {
            "account_id": account_id,
            "display_number": account_id,
            "name": victim.get("name", account_id),
            "branch_name": branch_name(account_id),
            "class_name": class_name(account_id),
        },
        "as_of": opened_at.isoformat(),
        "lookback_hours": 72,
        "candidate_transfers": cand_view,
        "disputed_tx_ids": [],
        "nodes": [{
            "account_id": account_id,
            "display_number": account_id,
            "name": victim.get("name", account_id),
            "account_type": victim.get("type", "personal"),
            "branch_name": branch_name(account_id),
            "hop": 0, "risk_level": "VICTIM",
            "legitimate_business": False, "is_boundary": False,
            "boundary_type": None, "boundary_label": None,
            "inflow_traced": 0.0, "outflow_traced": 0.0, "estimated_held": 0.0,
            "rules": [], "freeze_status": "none", "freeze": None,
            "priority_rank": None, "recommendation_reason": None,
            "allowed_actions": [],
        }],
        "edges": [],
        "summary": {
            "disputed_amount": float(match["reported_amount"] or 0),
            "held_in_gcb": 0.0, "freezable_amount": 0.0,
            "escalation_only_amount": 0.0, "secured_amount": 0.0,
            "exited_gcb": 0.0, "minutes_since_first_transfer": 0,
        },
        "timeline": [],
    }


def _open_event(source, case, match):
    status = match["status"]
    if source == "branch":
        br = (case.get("branch_report") or {}).get("reporting_branch_name") or "branch"
        amt = case.get("reported_amount")
        return f"Reported at {br} branch — reported GHS {amt:,.2f} ({status})"
    if source == "ussd":
        return f"Case opened — reported GHS {(case.get('reported_amount') or 0):,.2f} ({status})"
    amt = case.get("reported_amount")
    if amt is None:
        return "Case opened — no amount given"
    return f"Case opened — reported GHS {amt:,.2f} ({status})"
