"""
GCB Argus — tracing & flagging engine (victim-first, conservation-aware,
fan-out aggregated, structuring-aware, boundary-escalation-aware).

Everything is explainable: each flag is one sentence. Thresholds live in
config.py.
"""
import json
from datetime import datetime, timedelta

from config import (
    LOOKBACK_HOURS, HOP_WINDOW_HOURS, MAX_HOPS, MAX_NODES,
    RAPID_MINUTES, RAPID_RATIO, NEW_ACCOUNT_DAYS,
    REPEAT_MULE_MIN_CASES, REPEAT_MULE_WINDOW_DAYS,
    ESTABLISHED_MIN_AGE_DAYS, ESTABLISHED_MIN_TX,
    ESTABLISHED_MAX_COUNTERPARTIES, RISK_WEIGHTS, argus_now,
)
from constants import branch_name, class_name, format_account

DATA = "data"

# ---------------------------------------------------------------------------
# structuring thresholds (documented inline; move to config.py if preferred)
# ---------------------------------------------------------------------------
STRUCTURING_MIN_COUNT = 3          # at least 3 transfers to the same dest
STRUCTURING_MAX_INDIVIDUAL = 1000  # each individual transfer below GHS 1,000
STRUCTURING_WINDOW_SECONDS = 300   # all within 5 minutes
STRUCTURING_MIN_TOTAL = 1000       # aggregate must still be material

# ---------------------------------------------------------------------------
# boundary escalation (Phase 1/2 handoff metadata)
#
# status:
#   unnotified          — money left GCB, partner bank not yet contacted
#   notified            — partner notified, awaiting response
#   frozen_by_partner   — partner froze the equivalent funds
#   declined            — partner declined (funds already withdrawn)
#   escalated_to_eoco   — case referred to EOCO / FIC
#
# Keys are account_id of the boundary node. If a scenario doesn't pin a
# status, the default is "unnotified" — the honest Phase 1 answer.
# ---------------------------------------------------------------------------
DEMO_ESCALATIONS = {
    "EXT-CALBANK-0001": {
        "escalation_status": "frozen_by_partner",
        "escalation_ref": "GCB-FN-2026-0043",
        "notified_at": None,  # filled at trace time with argus_now() - 22 min
    },
    "MOMO-0244123456": {
        "escalation_status": "notified",
        "escalation_ref": "GCB-FN-2026-0042",
        "notified_at": None,  # filled at trace time with argus_now() - 5 min
    },
}


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------
def _load():
    with open(f"{DATA}/accounts.json") as f:
        accounts = {a["account_id"]: a for a in json.load(f)}
    with open(f"{DATA}/transactions.json") as f:
        transactions = json.load(f)
    with open(f"{DATA}/fraud_reports.json") as f:
        fraud_reports = json.load(f)
    return accounts, transactions, fraud_reports


def _dt(iso):
    return datetime.fromisoformat(iso)


# ---------------------------------------------------------------------------
# rules — pure functions, each returns (label, reason) or None
# ---------------------------------------------------------------------------
def rule_rapid_cashout(inflow_time, inflow_amount, outflows):
    """outflows: list of tx dicts already filtered to this account, after inflow."""
    for tx in outflows:
        dt_min = (_dt(tx["timestamp"]) - inflow_time).total_seconds() / 60
        if 0 <= dt_min <= RAPID_MINUTES and tx["amount"] >= inflow_amount * RAPID_RATIO:
            pct = tx["amount"] / inflow_amount * 100
            return ("Rapid Cash-Out",
                    f"{pct:.0f}% of the {inflow_amount:,.2f} received left within "
                    f"{dt_min:.0f} minutes.")
    return None


def rule_new_account(account, inflow_time):
    opened = _dt(account["opened"] + "T00:00:00")
    age_days = (inflow_time - opened).days
    if age_days <= NEW_ACCOUNT_DAYS:
        return ("Newly Opened Account",
                f"Account opened {age_days} day(s) before the transfer.")
    return None


def rule_repeat_mule(account_id, fraud_reports, stored_case_trails, as_of):
    """Count distinct prior fraud reports / stored cases (within window) whose
    trail_accounts include this account."""
    cutoff = as_of - timedelta(days=REPEAT_MULE_WINDOW_DAYS)
    seen = set()
    hits = 0
    for fr in fraud_reports:
        if account_id in fr.get("trail_accounts", []):
            rt = _dt(fr["reported_at"])
            if cutoff <= rt <= as_of and fr["id"] not in seen:
                seen.add(fr["id"]); hits += 1
    for cid, accs, opened_at in stored_case_trails:
        if account_id in accs:
            ot = _dt(opened_at)
            if cutoff <= ot <= as_of and cid not in seen:
                seen.add(cid); hits += 1
    if hits >= REPEAT_MULE_MIN_CASES:
        return ("Repeat Mule Account",
                f"Appears in {hits} prior fraud reports/cases in the last "
                f"{REPEAT_MULE_WINDOW_DAYS} days.")
    return None


def rule_established_business(account, transactions, as_of):
    """Safeguard. Returns True if the account looks like an established,
    low-fan-out business. NOT a risk flag on its own."""
    if account.get("type") != "business":
        return False
    opened = _dt(account["opened"] + "T00:00:00")
    age_days = (as_of - opened).days
    if age_days < ESTABLISHED_MIN_AGE_DAYS:
        return False
    counterparties, tx_count = set(), 0
    for tx in transactions:
        if tx["from"] == account["account_id"]:
            counterparties.add(tx["to"]); tx_count += 1
        elif tx["to"] == account["account_id"]:
            counterparties.add(tx["from"]); tx_count += 1
    return (tx_count >= ESTABLISHED_MIN_TX
            and len(counterparties) <= ESTABLISHED_MAX_COUNTERPARTIES)


def rule_settled_deposit(account_id, transactions, as_of):
    """
    A sizeable settled cheque or inbound bank transfer landed inside the
    72-hour window. Plausibly the account's own money, not the disputed
    trail. Returns (label, reason) or None. Not a risk flag on its own;
    used as a safeguard against freezing an innocent new account.
    """
    window_start = as_of - timedelta(hours=LOOKBACK_HOURS)
    recent = [
        t for t in transactions
        if t.get("to") == account_id
        and t.get("channel") in ("cheque_deposit", "bank_transfer_in")
        and window_start <= _dt(t["timestamp"]) <= as_of
    ]
    if not recent:
        return None
    largest = max(recent, key=lambda t: t["amount"])
    if largest["amount"] < 5000:
        return None
    return ("Settled Deposit",
            f"A settled deposit of GHS {largest['amount']:,.2f} arrived within "
            f"the last {LOOKBACK_HOURS} hours — treat with caution.")


# ---------------------------------------------------------------------------
# structuring rule — fires when many small transfers arrive at one node
# within a short window, each below the per-tx threshold but aggregating
# above the materiality floor. This is the "chunking" defence.
# ---------------------------------------------------------------------------
def rule_structuring(node):
    """
    node must carry: transfer_count (int), inflow_traced (float),
    and (optionally) max_individual_transfer (float).
    Returns (label, reason) or None.
    """
    count = int(node.get("transfer_count") or 0)
    total = float(node.get("inflow_traced") or 0.0)
    max_ind = float(node.get("max_individual_transfer") or 0.0)

    if count < STRUCTURING_MIN_COUNT:
        return None
    if total < STRUCTURING_MIN_TOTAL:
        return None
    # If we know the largest single transfer and it's above the ceiling,
    # this isn't structuring — it's a normal large transfer plus small ones.
    if max_ind and max_ind >= STRUCTURING_MAX_INDIVIDUAL:
        return None
    return ("Structuring Pattern",
            f"Inflow of GHS {total:,.2f} arrived as {count} transfers, "
            f"each below GHS {STRUCTURING_MAX_INDIVIDUAL:,} — consistent with "
            f"deliberate structuring to avoid per-transaction limits.")


# ---------------------------------------------------------------------------
# boundary escalation helper
# ---------------------------------------------------------------------------
def attach_escalation_status(nodes, as_of):
    """
    Mutate each boundary node to include escalation_status, escalation_ref,
    and notified_at. Defaults to "unnotified" when no demo record exists.

    `notified_at` is filled relative to `as_of` for the two seeded demo
    cases so it stays plausible every time the mock data regenerates.
    """
    for n in nodes:
        if not n.get("is_boundary"):
            continue
        record = DEMO_ESCALATIONS.get(n.get("account_id"))
        if record:
            n["escalation_status"] = record["escalation_status"]
            n["escalation_ref"] = record.get("escalation_ref")
            if record.get("notified_at"):
                n["notified_at"] = record["notified_at"]
            else:
                # Derive a plausible notified_at from the case's as_of.
                if n.get("account_id") == "EXT-CALBANK-0001":
                    n["notified_at"] = (as_of - timedelta(minutes=22)).replace(
                        microsecond=0).isoformat()
                elif n.get("account_id") == "MOMO-0244123456":
                    n["notified_at"] = (as_of - timedelta(minutes=5)).replace(
                        microsecond=0).isoformat()
                else:
                    n["notified_at"] = None
        else:
            n["escalation_status"] = "unnotified"
            n["escalation_ref"] = None
            n["notified_at"] = None
    return nodes


# ---------------------------------------------------------------------------
# fan-out aggregation
# ---------------------------------------------------------------------------
def _aggregate_fanout(transfers, window_seconds=STRUCTURING_WINDOW_SECONDS):
    """
    Group consecutive transfers to the SAME destination within `window_seconds`
    into one logical transfer.

    Returns a list of dicts:
      { to, amount, count, first_ts, last_ts, tx_ids, max_individual }
    """
    by_dest = {}
    for tx in transfers:
        by_dest.setdefault(tx["to"], []).append(tx)

    logical = []
    for dest, batch in by_dest.items():
        batch.sort(key=lambda t: t["timestamp"])
        group = [batch[0]]
        for tx in batch[1:]:
            dt = (_dt(tx["timestamp"]) - _dt(group[-1]["timestamp"])).total_seconds()
            if dt <= window_seconds:
                group.append(tx)
            else:
                logical.append(_make_logical(dest, group))
                group = [tx]
        if group:
            logical.append(_make_logical(dest, group))
    return logical


def _make_logical(dest, group):
    return {
        "to": dest,
        "amount": round(sum(t["amount"] for t in group), 2),
        "count": len(group),
        "first_ts": group[0]["timestamp"],
        "last_ts": group[-1]["timestamp"],
        "tx_ids": [t["id"] for t in group],
        "max_individual": round(max(t["amount"] for t in group), 2),
    }


# ---------------------------------------------------------------------------
# main entry point
# ---------------------------------------------------------------------------
def trace_funds(victim_account_id, disputed_tx_ids=None, as_of=None,
                stored_case_trails=None):
    """
    Returns a dict ready to become a case object (nodes/edges/summary/...).
    Raises ValueError with a message for 422-style conditions.
    """
    accounts, transactions, fraud_reports = _load()
    as_of = as_of or argus_now()
    stored_case_trails = stored_case_trails or []

    victim = accounts.get(victim_account_id)
    if victim is None:
        raise ValueError("Unknown victim account.")

    lookback_start = as_of - timedelta(hours=LOOKBACK_HOURS)

    # ---- 2.2 candidate transfers ----
    candidates = [
        tx for tx in transactions
        if tx["from"] == victim_account_id
        and lookback_start <= _dt(tx["timestamp"]) <= as_of
    ]
    candidates.sort(key=lambda t: t["timestamp"], reverse=True)
    if not candidates:
        raise ValueError("No outgoing transfers in the last 72 hours.")

    if disputed_tx_ids:
        disputed = [t for t in candidates if t["id"] in set(disputed_tx_ids)]
        if not disputed:
            raise ValueError("None of the disputed transaction IDs match a candidate transfer.")
    else:
        # Default: aggregate ALL outgoing transfers (structuring-aware).
        # If the fan-out is a single large transfer, this is equivalent to
        # picking it. If the victim was chunked, ALL chunks count.
        logical_candidates = _aggregate_fanout(candidates)
        if not logical_candidates:
            raise ValueError("No outgoing transfers in the last 72 hours.")
        # Pick the largest LOGICAL outgoing stream
        top = max(logical_candidates, key=lambda l: l["amount"])
        disputed = [t for t in candidates if t["id"] in set(top["tx_ids"])]

    disputed_ids = {t["id"] for t in disputed}
    disputed_amount = sum(t["amount"] for t in disputed)

    # ---- 2.3 hop-by-hop trace with conservation + fan-out aggregation ----
    nodes = {}
    edges = []
    inflow_traced = {}
    outflow_traced = {}
    transfer_counts = {}        # account_id -> cumulative transfer count
    max_individual = {}         # account_id -> max single transfer seen
    downstream = {}             # account_id -> set of direct downstream children
    arrivals = {}

    def ensure_victim_node():
        nodes[victim_account_id] = _node(
            victim_account_id, hop=0, risk_level="VICTIM",
            legitimate_business=False, is_boundary=False,
            boundary_type=None, boundary_label=None,
            rules=[], inflow=0.0, outflow=0.0,
            account_balance_before_hold=_safe_balance(victim),
        )

    ensure_victim_node()

    # Seed: aggregate victim's disputed transfers by destination.
    victim_logical = _aggregate_fanout(disputed)
    frontier = []
    for lg in victim_logical:
        inflow_traced[victim_account_id] = round(
            inflow_traced.get(victim_account_id, 0.0) + lg["amount"], 2)
        transfer_counts[victim_account_id] = (
            transfer_counts.get(victim_account_id, 0) + lg["count"])
        arrivals.setdefault(victim_account_id, lg["first_ts"])

        # One logical edge per destination
        edges.append(_logical_edge(
            from_id=victim_account_id, to_id=lg["to"],
            amount=lg["amount"], count=lg["count"],
            first_ts=lg["first_ts"], last_ts=lg["last_ts"],
            channel=_channel_for_group(disputed, lg["tx_ids"]),
            hop=1,
        ))
        frontier.append((lg["to"], _dt(lg["last_ts"]), lg["amount"], lg["count"],
                         lg["max_individual"]))

    seen_nodes = {victim_account_id}

    for _hop in range(1, MAX_HOPS + 1):
        next_frontier = []
        for (acc_id, arrival_time, amount_arrived, count_arrived, max_ind) in frontier:
            if len(nodes) >= MAX_NODES:
                break

            acc = accounts.get(acc_id)
            is_boundary = acc is None
            if (acc_id.startswith("MOMO-")
                    or acc_id.startswith("EXT-")
                    or acc_id.startswith("MERCHANT-")
                    or acc_id.startswith("ECOM-")):
                is_boundary = True

            if is_boundary:
                if acc_id not in nodes:
                    nodes[acc_id] = _node(
                        acc_id, hop=_hop, risk_level="BOUNDARY",
                        legitimate_business=False, is_boundary=True,
                        boundary_type=_boundary_type_for(acc_id),
                        boundary_label=_boundary_label(acc_id, amount_arrived),
                        rules=[], inflow=amount_arrived, outflow=0.0,
                        account_balance_before_hold=0.0,
                    )
                inflow_traced[acc_id] = round(
                    inflow_traced.get(acc_id, 0.0) + amount_arrived, 2)
                transfer_counts[acc_id] = transfer_counts.get(acc_id, 0) + count_arrived
                continue

            if acc_id not in nodes:
                nodes[acc_id] = _node(
                    acc_id, hop=_hop, risk_level=None,
                    legitimate_business=False, is_boundary=False,
                    boundary_type=None, boundary_label=None,
                    rules=[], inflow=0.0, outflow=0.0,
                    account_balance_before_hold=_safe_balance(acc),
                )
            inflow_traced[acc_id] = round(
                inflow_traced.get(acc_id, 0.0) + amount_arrived, 2)
            transfer_counts[acc_id] = transfer_counts.get(acc_id, 0) + count_arrived
            max_individual[acc_id] = max(max_individual.get(acc_id, 0.0), max_ind)
            arrivals.setdefault(acc_id, arrival_time.isoformat())

            # --- follow outgoing from this account ---
            hop_end = arrival_time + timedelta(hours=HOP_WINDOW_HOURS)
            outgoing = [
                tx for tx in transactions
                if tx["from"] == acc_id
                and arrival_time < _dt(tx["timestamp"]) <= min(hop_end, as_of)
            ]
            outgoing.sort(key=lambda t: t["timestamp"])

            # Aggregate this account's outgoing before walking
            logical_out = _aggregate_fanout(outgoing)
            remaining = amount_arrived
            for lg in logical_out:
                if remaining <= 0:
                    break
                dest = lg["to"]
                is_channel_boundary = _is_channel_boundary(lg, outgoing)
                dest_in_accounts = dest in accounts
                traced = min(lg["amount"], remaining)
                if traced <= 0:
                    continue
                remaining -= traced
                outflow_traced[acc_id] = round(
                    outflow_traced.get(acc_id, 0.0) + traced, 2)

                dest_boundary = (
                    is_channel_boundary
                    or not dest_in_accounts
                    or dest.startswith("MOMO-")
                    or dest.startswith("EXT-")
                    or dest.startswith("MERCHANT-")
                    or dest.startswith("ECOM-")
                )

                edges.append(_logical_edge(
                    from_id=acc_id, to_id=dest,
                    amount=traced, count=lg["count"],
                    first_ts=lg["first_ts"], last_ts=lg["last_ts"],
                    channel=_channel_for_group(outgoing, lg["tx_ids"]),
                    hop=nodes[acc_id]["hop"] + 1,
                ))

                downstream.setdefault(acc_id, set()).add(dest)

                if dest_boundary:
                    if dest not in nodes:
                        nodes[dest] = _node(
                            dest,
                            hop=nodes[acc_id]["hop"] + 1,
                            risk_level="BOUNDARY",
                            legitimate_business=False, is_boundary=True,
                            boundary_type=_boundary_type_for(
                                dest, _channel_for_group(outgoing, lg["tx_ids"])),
                            boundary_label=_boundary_label(dest, traced),
                            rules=[], inflow=traced, outflow=0.0,
                            account_balance_before_hold=0.0,
                        )
                        inflow_traced[dest] = round(
                            inflow_traced.get(dest, 0.0) + traced, 2)
                        transfer_counts[dest] = transfer_counts.get(dest, 0) + lg["count"]
                    else:
                        nodes[dest]["inflow_traced"] = round(
                            nodes[dest].get("inflow_traced", 0.0) + traced, 2)
                        inflow_traced[dest] = round(
                            inflow_traced.get(dest, 0.0) + traced, 2)
                        transfer_counts[dest] = (
                            transfer_counts.get(dest, 0) + lg["count"])
                else:
                    if dest not in seen_nodes:
                        seen_nodes.add(dest)
                        next_frontier.append((
                            dest, _dt(lg["last_ts"]), traced,
                            lg["count"], lg["max_individual"],
                        ))
                    else:
                        inflow_traced[dest] = round(
                            inflow_traced.get(dest, 0.0) + traced, 2)
                        transfer_counts[dest] = (
                            transfer_counts.get(dest, 0) + lg["count"])
                        max_individual[dest] = max(
                            max_individual.get(dest, 0.0), lg["max_individual"])

        frontier = next_frontier
        if not frontier:
            break

    # ---- fill node scalars ----
    for acc_id, node in nodes.items():
        node["inflow_traced"] = round(inflow_traced.get(acc_id, 0.0), 2)
        node["outflow_traced"] = round(outflow_traced.get(acc_id, 0.0), 2)
        node["estimated_held"] = round(
            max(0.0, node["inflow_traced"] - node["outflow_traced"]), 2)
        node["transfer_count"] = int(transfer_counts.get(acc_id, 1))
        node["max_individual_transfer"] = round(
            max_individual.get(acc_id, 0.0), 2)
        node["downstream_branches"] = len(downstream.get(acc_id, set()))
        node["structuring_count"] = (
            node["transfer_count"] if node["transfer_count"] >= 3 else 0)

    # ---- scoring rules on non-boundary, non-victim nodes ----
    for acc_id, node in nodes.items():
        if node["is_boundary"] or node["risk_level"] == "VICTIM":
            continue
        acc = accounts.get(acc_id)
        if acc is None:
            continue
        inflow_time_iso = arrivals.get(acc_id)
        inflow_time = _dt(inflow_time_iso) if inflow_time_iso else as_of

        rules_fired = []

        outflows = [tx for tx in transactions if tx["from"] == acc_id]
        rc = rule_rapid_cashout(inflow_time, node["inflow_traced"], outflows)
        if rc:
            rules_fired.append({"label": rc[0], "reason": rc[1]})

        na = rule_new_account(acc, inflow_time)
        if na:
            rules_fired.append({"label": na[0], "reason": na[1]})

        rm = rule_repeat_mule(acc_id, fraud_reports, stored_case_trails, as_of)
        if rm:
            rules_fired.append({"label": rm[0], "reason": rm[1]})

        st = rule_structuring(node)
        if st:
            rules_fired.append({"label": st[0], "reason": st[1]})

        repeat_mule_fired = any(r["label"] == "Repeat Mule Account"
                                for r in rules_fired)
        structuring_fired = any(r["label"] == "Structuring Pattern"
                                for r in rules_fired)

        sd = rule_settled_deposit(acc_id, transactions, as_of)
        settled_deposit = bool(sd)
        if sd:
            rules_fired.append({"label": sd[0], "reason": sd[1]})

        legit = (rule_established_business(acc, transactions, as_of)
                 or settled_deposit)
        # never suppress a repeat mule or a structuring node
        if legit and (repeat_mule_fired or structuring_fired):
            legit = False
        node["legitimate_business"] = legit

        if legit:
            node["risk_level"] = "SUPPRESSED"
        elif len(rules_fired) >= 2:
            node["risk_level"] = "HIGH"
        elif len(rules_fired) == 1:
            node["risk_level"] = "MEDIUM"
        else:
            node["risk_level"] = "NONE"

        node["rules"] = rules_fired

    # ---- boundary escalation metadata ----
    attach_escalation_status(list(nodes.values()), as_of)

    # ---- freeze priority ----
    _rank_priorities(nodes, disputed_amount)

    # ---- summary ----
    held_in_gcb = sum(n["estimated_held"] for n in nodes.values()
                      if not n["is_boundary"] and n["risk_level"] != "VICTIM")
    freezable = sum(n["estimated_held"] for n in nodes.values()
                    if not n["is_boundary"] and n["risk_level"] != "VICTIM"
                    and not n["legitimate_business"])
    escalation_only = sum(n["estimated_held"] for n in nodes.values()
                          if n["legitimate_business"])
    exited_gcb = sum(n["inflow_traced"] for n in nodes.values() if n["is_boundary"])

    first_transfer = min((_dt(d["timestamp"]) for d in disputed), default=as_of)
    minutes_since = int((as_of - first_transfer).total_seconds() // 60)

    summary = {
        "disputed_amount": round(disputed_amount, 2),
        "held_in_gcb": round(held_in_gcb, 2),
        "freezable_amount": round(freezable, 2),
        "escalation_only_amount": round(escalation_only, 2),
        "secured_amount": 0.0,
        "exited_gcb": round(exited_gcb, 2),
        "minutes_since_first_transfer": minutes_since,
    }

    return {
        "victim": {
            "account_id": victim_account_id,
            "display_number": format_account(victim_account_id),
            "name": victim["name"],
            "branch_name": branch_name(victim_account_id),
            "class_name": class_name(victim_account_id),
            "account_balance_before_hold": _safe_balance(victim),
        },
        "as_of": as_of.replace(microsecond=0).isoformat(),
        "lookback_hours": LOOKBACK_HOURS,
        "candidate_transfers": [{
            "tx_id": t["id"],
            "to": t["to"],
            "to_name": accounts.get(t["to"], {}).get("name", t["to"]),
            "amount": t["amount"],
            "timestamp": t["timestamp"],
            "channel": t["channel"],
            "is_disputed": t["id"] in disputed_ids,
        } for t in candidates],
        "disputed_tx_ids": [t["id"] for t in disputed],
        "nodes": list(nodes.values()),
        "edges": edges,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _safe_balance(account):
    """Best-effort available balance for the freeze-preview panel."""
    if not account:
        return 0.0
    b = account.get("account_balance_before_hold")
    if b is not None:
        return float(b)
    # Fallback: a plausible synthetic balance so the UI preview is useful
    # even on seeded data that predates this field.
    return 0.0


def _channel_for_group(source_txs, tx_ids):
    for tx in source_txs:
        if tx["id"] in set(tx_ids):
            return tx["channel"]
    return "internal_transfer"


def _is_channel_boundary(logical_tx, source_txs):
    ch = _channel_for_group(source_txs, logical_tx["tx_ids"])
    return ch in ("momo_cashout", "interbank_transfer",
                  "card_purchase", "ecommerce_settlement")


def _node(acc_id, hop, risk_level, legitimate_business, is_boundary,
          boundary_type, boundary_label, rules, inflow, outflow,
          account_balance_before_hold=0.0):
    return {
        "account_id": acc_id,
        "display_number": format_account(acc_id),
        "name": _name_for(acc_id),
        "account_type": _type_for(acc_id),
        "branch_name": branch_name(acc_id) if not is_boundary else None,
        "hop": hop,
        "risk_level": risk_level,
        "legitimate_business": legitimate_business,
        "is_boundary": is_boundary,
        "boundary_type": boundary_type,
        "boundary_label": boundary_label,
        "inflow_traced": round(inflow, 2),
        "outflow_traced": round(outflow, 2),
        "estimated_held": round(inflow - outflow, 2),
        "account_balance_before_hold": round(account_balance_before_hold, 2),
        "transfer_count": 1,
        "max_individual_transfer": 0.0,
        "downstream_branches": 0,
        "structuring_count": 0,
        "rules": rules,
        "freeze_status": "none",
        "freeze": None,
        "priority_rank": None,
        "recommendation_reason": None,
        "allowed_actions": [],
        "escalation_status": None,
        "escalation_ref": None,
        "notified_at": None,
    }


def _name_for(acc_id):
    if acc_id.startswith("MOMO-"):
        return f"Mobile Money Wallet {acc_id.split('-', 1)[1][:4]}…"
    if acc_id.startswith("MERCHANT-"):
        return f"Merchant — {acc_id.split('-', 1)[1]}"
    if acc_id.startswith("ECOM-"):
        return f"E-commerce merchant {acc_id.split('-', 1)[1]}"
    if acc_id.startswith("EXT-"):
        return "External Bank Account"
    accounts, _, _ = _load()
    return accounts.get(acc_id, {}).get("name", acc_id)


def _type_for(acc_id):
    if (acc_id.startswith("MOMO-") or acc_id.startswith("EXT-")
            or acc_id.startswith("MERCHANT-") or acc_id.startswith("ECOM-")):
        return "external"
    accounts, _, _ = _load()
    return accounts.get(acc_id, {}).get("type", "unknown")


def _boundary_type_for(acc_id, channel=None):
    if acc_id.startswith("MOMO-") or channel == "momo_cashout":
        return "mobile_money"
    if (acc_id.startswith("MERCHANT-") or acc_id.startswith("ECOM-")
            or channel in ("card_purchase", "ecommerce_settlement")):
        return "merchant"
    return "external_bank"


def _boundary_label(acc_id, amount):
    if acc_id.startswith("MOMO-") or acc_id == "MOMO-0244123456":
        return f"Left GCB via mobile money — GHS {amount:,.2f} — Phase 2 limit"
    if acc_id.startswith("MERCHANT-") or acc_id.startswith("ECOM-"):
        return (f"Left GCB via card / e-commerce settlement — "
                f"GHS {amount:,.2f} — card rails")
    return f"Left GCB via interbank transfer — GHS {amount:,.2f} — Phase 2 limit"


def _logical_edge(from_id, to_id, amount, count, first_ts, last_ts,
                  channel, hop):
    return {
        "tx_id": first_ts,  # placeholder for compatibility; real ids below
        "from": from_id,
        "to": to_id,
        "amount": round(amount, 2),
        "traced_amount": round(amount, 2),
        "timestamp": last_ts,
        "channel": channel,
        "hop": hop,
        "transfer_count": int(count),
        "first_ts": first_ts,
        "last_ts": last_ts,
    }


def _rank_priorities(nodes, disputed_amount):
    """
    Priority = held × risk_weight
             + 0.5 × structuring_bonus
             + 0.3 × hub_bonus
    """
    ranked = []
    for n in nodes.values():
        if n["is_boundary"] or n["risk_level"] == "VICTIM":
            continue
        if n["legitimate_business"]:
            continue
        if n["estimated_held"] <= 0:
            continue
        weight = RISK_WEIGHTS.get(n["risk_level"], 0.0)
        base = n["estimated_held"] * weight
        structuring_bonus = 0.5 * (n.get("structuring_count") or 0) * 10.0
        hub_bonus = 0.3 * (n.get("downstream_branches") or 0) * 25.0
        n["_priority_score"] = base + structuring_bonus + hub_bonus
        ranked.append(n)

    ranked.sort(key=lambda x: x["_priority_score"], reverse=True)
    for i, n in enumerate(ranked, start=1):
        n["priority_rank"] = i
        if i == 1:
            pct = (n["estimated_held"] / disputed_amount * 100) if disputed_amount else 0
            bits = [f"holds an estimated GHS {n['estimated_held']:,.2f} "
                    f"({pct:.0f}% of the disputed amount)"]
            if (n.get("structuring_count") or 0) >= 3:
                bits.append(f"fed by {n['structuring_count']} small transfers "
                            f"(structuring pattern)")
            if (n.get("downstream_branches") or 0) > 1:
                bits.append(f"feeds {n['downstream_branches']} downstream hops")
            n["recommendation_reason"] = "; ".join(bits) + "."
    for n in nodes.values():
        n.pop("_priority_score", None)
