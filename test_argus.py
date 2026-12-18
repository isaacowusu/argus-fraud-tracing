"""
GCB Argus tests. ARGUS_FIXED_NOW pins the clock; mock data is regenerated on
import so the fixtures match the test clock.

Account numbers are 13 plain digits everywhere. No hyphens.
"""
import os
from datetime import datetime

os.environ["ARGUS_FIXED_NOW"] = "2026-10-05T10:00:00"

import generate_mock_data
generate_mock_data.write()

import trace_engine
from constants import parse_account, format_account


# --- constants -------------------------------------------------------------
def test_format_and_parse_roundtrip():
    # format_account returns plain digits now — no hyphens, ever.
    assert format_account("2061010000001") == "2061010000001"
    # parse_account still accepts hyphens and spaces on input and always
    # returns plain digits.
    assert parse_account("206-101-0000001")[0] == "2061010000001"
    assert parse_account("206 101 0000001")[0] == "2061010000001"


def test_parse_rejects_bad():
    assert parse_account("123")[1] is not None
    assert parse_account("9991010000001")[1] is not None  # unknown branch
    assert parse_account("2069990000001")[1] is not None  # unknown class


# --- scenario 1 ------------------------------------------------------------
def test_s1_shape_and_totals():
    r = trace_engine.trace_funds("2061010000001")
    node_ids = {n["account_id"] for n in r["nodes"]}
    assert "2061010000001" in node_ids        # victim
    assert "2011010000002" in node_ids        # Kojo
    assert "2171410000003" in node_ids        # Yaw
    assert "2011010000004" in node_ids        # Agent
    boundary = [n for n in r["nodes"] if n["is_boundary"]]
    assert len(boundary) == 1
    assert boundary[0]["boundary_type"] == "mobile_money"
    assert len(r["edges"]) == 4
    assert r["summary"]["disputed_amount"] == 4800.00
    assert r["summary"]["held_in_gcb"] == 4600.00
    assert r["summary"]["exited_gcb"] == 200.00


def test_s1_risk_levels():
    r = trace_engine.trace_funds("2061010000001")
    by_id = {n["account_id"]: n for n in r["nodes"]}
    assert by_id["2011010000002"]["risk_level"] == "HIGH"
    assert by_id["2171410000003"]["risk_level"] == "HIGH"
    assert by_id["2171410000003"]["legitimate_business"] is False
    assert by_id["2011010000004"]["risk_level"] == "NONE"


def test_s1_priority_order():
    r = trace_engine.trace_funds("2061010000001")
    ranked = sorted([n for n in r["nodes"] if n["priority_rank"]],
                    key=lambda n: n["priority_rank"])
    assert [n["account_id"] for n in ranked] == \
           ["2011010000004", "2011010000002", "2171410000003"]
    assert ranked[0]["recommendation_reason"]


def test_s1_held_per_node():
    r = trace_engine.trace_funds("2061010000001")
    by_id = {n["account_id"]: n for n in r["nodes"]}
    assert by_id["2011010000002"]["estimated_held"] == 300.00
    assert by_id["2171410000003"]["estimated_held"] == 200.00
    assert by_id["2011010000004"]["estimated_held"] == 4100.00


# --- scenario 2 ------------------------------------------------------------
def test_s2_totals_and_suppression():
    r = trace_engine.trace_funds("2061010000010")
    by_id = {n["account_id"]: n for n in r["nodes"]}
    assert r["summary"]["disputed_amount"] == 2500.00
    assert by_id["1071010000011"]["risk_level"] == "HIGH"
    assert by_id["1071010000011"]["estimated_held"] == 100.00
    assert by_id["2061410000012"]["legitimate_business"] is True
    assert by_id["2061410000012"]["risk_level"] == "SUPPRESSED"
    assert by_id["2061410000013"]["legitimate_business"] is True
    assert by_id["2061410000013"]["risk_level"] == "SUPPRESSED"
    assert r["summary"]["freezable_amount"] == 100.00
    assert r["summary"]["escalation_only_amount"] == 2400.00


def test_s2_priority():
    r = trace_engine.trace_funds("2061010000010")
    ranked = [n for n in r["nodes"] if n["priority_rank"] == 1]
    assert len(ranked) == 1
    assert ranked[0]["account_id"] == "1071010000011"


# --- conservation invariants (every node of every case) --------------------
def test_conservation_invariants():
    for victim in ("2061010000001", "2061010000010"):
        r = trace_engine.trace_funds(victim)
        for n in r["nodes"]:
            assert 0 <= n["outflow_traced"] <= n["inflow_traced"] + 1e-9
            assert n["estimated_held"] >= -1e-9
        per_from = {}
        for e in r["edges"]:
            per_from[e["from"]] = per_from.get(e["from"], 0.0) + e["traced_amount"]
        for n in r["nodes"]:
            if n["is_boundary"]:
                continue
            assert per_from.get(n["account_id"], 0.0) <= n["inflow_traced"] + 1e-9


# --- error path ------------------------------------------------------------
def test_no_candidates_raises():
    import pytest
    with pytest.raises(ValueError):
        trace_engine.trace_funds("2221010000025")  # nobody, no outgoing tx


# --- scenario 4: merchant boundary (Stage 2a) ------------------------------
def test_card_purchase_creates_merchant_boundary():
    """
    Ama's GHS 1,200.00 card purchase must produce a boundary node of type
    "merchant". The engine treats card / e-commerce rails like MoMo: money
    that has left GCB and cannot be traced further, and cannot be frozen.
    """
    import json
    with open("data/transactions.json") as f:
        txs = json.load(f)
    card_tx = [t for t in txs
               if t.get("channel") == "card_purchase"
               and t.get("from") == "2061010000001"]
    assert card_tx, "mock data must contain the card purchase (Scenario 4)"
    tx_id = card_tx[0]["id"]

    r = trace_engine.trace_funds(
        "2061010000001",
        disputed_tx_ids=[tx_id],
    )
    merchant = [n for n in r["nodes"] if n.get("boundary_type") == "merchant"]
    assert merchant, "expected a merchant boundary node"
    # A boundary node is not freezable — no priority rank
    assert merchant[0]["priority_rank"] is None


# --- settled-deposit safeguard (Stage 2a) ----------------------------------
def test_settled_deposit_rule_shape():
    """
    The rule fires only on recent cheque_deposit / bank_transfer_in over
    5,000. The current mock data has no such transaction, so it returns None
    for every account. This test documents the negative case, so that when a
    cheque_deposit transaction is added to the mock data the test fails and
    forces a re-check.
    """
    from trace_engine import rule_settled_deposit
    from config import argus_now
    accounts, transactions, _ = trace_engine._load()
    for acc_id in accounts:
        assert rule_settled_deposit(acc_id, transactions, argus_now()) is None
