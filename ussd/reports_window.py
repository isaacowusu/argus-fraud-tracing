"""
Per-phone report counters and duplicate detection.

Both features live on top of the audit_log table so they survive a restart,
need no schema change, and stay consistent with what is already recorded for
governance.
"""
import json
from datetime import timedelta

from config import USSD_MAX_REPORTS_PER_HOUR, utc_now


# ---------------------------------------------------------------------------
# per-hour limit
# ---------------------------------------------------------------------------
def count_recent_reports(conn, phone_masked, window_minutes: int = 60) -> int:
    """Count `ussd_report_received` audit entries for this masked phone."""
    cutoff = (utc_now() - timedelta(minutes=window_minutes)
              ).replace(microsecond=0).isoformat()
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM audit_log "
        "WHERE action='ussd_report_received' "
        "  AND detail LIKE ? "
        "  AND ts >= ?",
        (f"%phone={phone_masked}%", cutoff),
    ).fetchone()
    return int(row["c"]) if row else 0


def over_hourly_limit(conn, phone_masked) -> bool:
    return count_recent_reports(conn, phone_masked, window_minutes=60) \
        >= USSD_MAX_REPORTS_PER_HOUR


# ---------------------------------------------------------------------------
# duplicate detection
# ---------------------------------------------------------------------------
def find_duplicate_case(conn, account_id, reported_amount,
                        within_hours: int = 24):
    """
    Return the case_id of an open USSD case for the same (account, amount)
    opened within `within_hours`, else None.

    Only USSD-sourced cases are considered. Only statuses that represent
    "still active" are considered, so a case that has since been closed does
    NOT suppress a fresh report.
    """
    cutoff = (utc_now() - timedelta(hours=within_hours)
              ).replace(microsecond=0).isoformat()

    rows = conn.execute(
        "SELECT case_id, status, opened_at, payload_json FROM cases "
        "WHERE status IN ('Open','Needs triage') "
        "  AND opened_at >= ? "
        "ORDER BY opened_at DESC",
        (cutoff,),
    ).fetchall()

    target_amount = round(float(reported_amount), 2)
    target_account = str(account_id)

    for r in rows:
        try:
            payload = json.loads(r["payload_json"])
        except (TypeError, ValueError):
            continue

        if payload.get("source") != "ussd":
            continue
        victim = payload.get("victim") or {}
        if victim.get("account_id") != target_account:
            continue

        reported = payload.get("reported_amount")
        if reported is None:
            reported = (payload.get("summary") or {}).get("disputed_amount")
        try:
            reported = round(float(reported), 2)
        except (TypeError, ValueError):
            continue

        if reported == target_amount:
            return r["case_id"]

    return None
