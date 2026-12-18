"""
Amount matching over the victim's own outgoing transfers.

Public:
    match_disputed_transfers(victim_account, reported_amount, as_of,
                             lookback_hours=72, disputed_tx_ids=None) -> dict

  * candidates are the victim's outgoing transfers in the last `lookback_hours`
  * "exact"       -> one transfer equals the reported amount to the pesewa
  * "combination" -> up to 3 transfers sum to the reported amount
  * "fan_out"     -> a batch of transfers within a short window (across multiple
                     destinations) sums to the reported amount. Catches structuring.
  * "none"        -> no candidate equals, sums, or fans out to it
  * "not_provided"-> reported_amount is None/unknown
  * "manual"      -> caller supplied disputed_tx_ids whose total differs

All comparisons in integer pesewas. Never compare floats for equality.

Read-only. Loads the same data/*.json files that trace_engine uses.
"""
import json
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timedelta

from config import LOOKBACK_HOURS

DATA = "data"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _load_tx():
    with open(f"{DATA}/transactions.json") as f:
        return json.load(f)


def _dt(iso):
    return datetime.fromisoformat(iso)


def to_pesewas(x) -> int:
    """Money as integer pesewas. Raises on non-numeric input."""
    return int((Decimal(str(x)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_pesewas(p: int) -> Decimal:
    return (Decimal(p) / 100).quantize(Decimal("0.01"))


def normalize_amount_check(obj):
    """
    Return the amount_check as an object, accepting the legacy string form.
    Used on read (decorate case, old rows) so callers get a consistent shape.
    """
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, str):
        return {
            "status": obj,
            "reported_amount": None,
            "tx_ids": [],
            "matched_total": None,
            "difference": None,
            "ambiguous": False,
        }
    return None


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------
def match_disputed_transfers(victim_account, reported_amount, as_of,
                             lookback_hours=LOOKBACK_HOURS,
                             disputed_tx_ids=None):
    """
    Find which of the victim's own outgoing transfers (or a small combination)
    matches the amount the customer reported as lost.
    """
    start = as_of - timedelta(hours=lookback_hours)

    candidates = [
        t for t in _load_tx()
        if t.get("from") == victim_account
        and start <= _dt(t["timestamp"]) <= as_of
    ]
    candidates.sort(key=lambda t: t["timestamp"], reverse=True)

    # ---- explicit choice by the analyst --------------------------------
    if disputed_tx_ids:
        chosen = [t for t in candidates if t["id"] in set(disputed_tx_ids)]
        total = sum(to_pesewas(t["amount"]) for t in chosen)
        reported_p = None if reported_amount is None else to_pesewas(reported_amount)
        if reported_p is None:
            status = "manual"
            diff = None
        elif total == reported_p:
            status = "exact" if len(chosen) == 1 else "combination"
            diff = Decimal("0.00")
        else:
            status = "manual"
            diff = from_pesewas(abs(total - reported_p))
        return {
            "status": status,
            "reported_amount": None if reported_p is None else from_pesewas(reported_p),
            "tx_ids": [t["id"] for t in chosen],
            "matched_total": from_pesewas(total),
            "difference": diff,
            "ambiguous": False,
        }

    # ---- no amount provided --------------------------------------------
    if reported_amount is None:
        return {
            "status": "not_provided",
            "reported_amount": None,
            "tx_ids": [],
            "matched_total": None,
            "difference": None,
            "ambiguous": False,
        }

    reported_p = to_pesewas(reported_amount)

    # ---- 1. exact -------------------------------------------------------
    exacts = [t for t in candidates if to_pesewas(t["amount"]) == reported_p]
    if exacts:
        chosen = exacts[0]
        return {
            "status": "exact",
            "reported_amount": from_pesewas(reported_p),
            "tx_ids": [chosen["id"]],
            "matched_total": from_pesewas(reported_p),
            "difference": Decimal("0.00"),
            "ambiguous": len(exacts) > 1,
        }

    # ---- 2. combination of 2 or 3 --------------------------------------
    n = len(candidates)
    for i in range(n):
        ai = to_pesewas(candidates[i]["amount"])
        for j in range(i + 1, n):
            aj = to_pesewas(candidates[j]["amount"])
            s2 = ai + aj
            if s2 == reported_p:
                return {
                    "status": "combination",
                    "reported_amount": from_pesewas(reported_p),
                    "tx_ids": [candidates[i]["id"], candidates[j]["id"]],
                    "matched_total": from_pesewas(s2),
                    "difference": Decimal("0.00"),
                    "ambiguous": False,
                }
            for k in range(j + 1, n):
                ak = to_pesewas(candidates[k]["amount"])
                s3 = s2 + ak
                if s3 == reported_p:
                    return {
                        "status": "combination",
                        "reported_amount": from_pesewas(reported_p),
                        "tx_ids": [
                            candidates[i]["id"],
                            candidates[j]["id"],
                            candidates[k]["id"],
                        ],
                        "matched_total": from_pesewas(s3),
                        "difference": Decimal("0.00"),
                        "ambiguous": False,
                    }

    # ---- 3. fan-out (structuring) --------------------------------------
    fan_out = _find_fan_out(candidates, reported_p)
    if fan_out is not None:
        return fan_out

    # ---- 4. none --------------------------------------------------------
    return {
        "status": "none",
        "reported_amount": from_pesewas(reported_p),
        "tx_ids": [],
        "matched_total": Decimal("0.00"),
        "difference": from_pesewas(reported_p),
        "ambiguous": False,
    }


def _find_fan_out(candidates, reported_p, window_seconds=300):
    """
    Look for a batch of transfers within `window_seconds` (across ALL
    destinations) whose total meets or exceeds the reported amount.

    This catches structuring: the victim splits GHS 4,800 into 12 × GHS 400
    transfers going to 4 different mules, all interleaved in under 5 minutes.
    No single destination receives 4,800; only the batch as a whole does.
    """
    if not candidates:
        return None

    # Sort ascending so we walk forward in time
    ordered = sorted(candidates, key=lambda t: t["timestamp"])

    best_match = None
    n = len(ordered)

    for i in range(n):
        group = [ordered[i]]
        total = to_pesewas(ordered[i]["amount"])
        start_dt = _dt(ordered[i]["timestamp"])

        # Walk forward, adding transfers that fall in the window
        for j in range(i + 1, n):
            dt = (_dt(ordered[j]["timestamp"]) - start_dt).total_seconds()
            if dt > window_seconds:
                break
            group.append(ordered[j])
            total += to_pesewas(ordered[j]["amount"])
            
            if total >= reported_p:
                # Prefer the group with the closest total to the reported amount
                if best_match is None or abs(total - reported_p) < best_match["_diff"]:
                    best_match = {
                        "status": "fan_out",
                        "reported_amount": from_pesewas(reported_p),
                        "tx_ids": [t["id"] for t in group],
                        "matched_total": from_pesewas(total),
                        "difference": from_pesewas(total - reported_p),
                        "ambiguous": False,
                        "_diff": abs(total - reported_p),
                    }
                break

    if best_match:
        best_match.pop("_diff", None)
    return best_match
