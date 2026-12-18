"""
Regenerate data/{accounts,transactions,fraud_reports}.json anchored to
argus_now() (LOCAL wall-clock time).

Run at import-time by app startup (see app.py). Does NOT touch the database.
Deterministic (seed=42).

Scenarios modelled:
  1. Fast layering             (Ama -> Kojo -> Yaw -> agent -> MoMo)
  2. Legit business in path    (Nana -> Kwesi -> Adom -> Adom Supplier)
  3. no suspicious outgoing    (used by USSD Scenario 3, Efua Owusu)
  4. Card purchase to merchant (Ama -> card rails, boundary node)
  5. Structured sweep          (Kofi -> 4 mules, 12 x 400 in 77s)
  6. External bank exit        (Yaw -> EXT-CALBANK-0001)
"""
import json
import os
import random
from datetime import timedelta

from config import argus_now
from constants import BRANCH_NAME_TO_CODE, TYPE_TO_CLASS

OUT = "data"
random.seed(42)


def _iso(dt):
    return dt.replace(microsecond=0).isoformat()


def _derive_ghana_card(account_id):
    """
    Derive a deterministic Ghana Card from a 13-digit account id.
    Format: GHA-XXXXXXXXX-D  (3 alpha, 9 digits, 1 numeric check digit).
    """
    body = account_id[-9:]
    total = 0
    for i, ch in enumerate(reversed(body)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    check = (10 - (total % 10)) % 10
    return f"GHA-{body}-{check}"


def _balance_for(account_id, seed=None):
    if seed is None:
        seed = account_id
    rnd = random.Random(seed)
    return round(rnd.uniform(8_000, 250_000) / 100.0 * 100.0, 2)


def build():
    now = argus_now()
    accounts, transactions, fraud_reports = [], [], []
    tx_counter = [1000]

    def add_acc(acc_id, name, typ, branch, opened, ghana_card=None):
        if ghana_card is None:
            ghana_card = _derive_ghana_card(acc_id)
        accounts.append({
            "account_id": acc_id,
            "name": name,
            "type": typ,
            "branch_code": BRANCH_NAME_TO_CODE[branch],
            "class_code": TYPE_TO_CLASS[typ],
            "opened": opened,
            "ghana_card": ghana_card,
            "account_balance_before_hold": _balance_for(acc_id),
        })

    def add_tx(frm, to, amount, ts, channel="internal_transfer"):
        tx_counter[0] += 1
        transactions.append({
            "id": f"TX-{tx_counter[0]}",
            "from": frm, "to": to, "amount": float(amount),
            "timestamp": _iso(ts), "channel": channel,
        })

    # =====================================================================
    # ACCOUNTS
    # =====================================================================

    # --- Scenario 1: Fast layering ---------------------------------------
    add_acc("2061010000001", "Ama Boateng",         "personal", "Nkawkaw",   "2019-03-11")
    add_acc("2011010000002", "Kojo Mensah",         "personal", "Koforidua",
            (now - timedelta(days=7, minutes=44)).date().isoformat())
    add_acc("2171410000003", "Yaw Darko Ent.",      "business", "Kibi",      "2018-01-15")
    add_acc("2011010000004", "GH-MoMo Cashout Agt", "personal", "Koforidua",
            (now - timedelta(days=64)).date().isoformat())

    # --- Scenario 2: Legitimate business in the path ---------------------
    add_acc("2061010000010", "Nana Yeboah",         "personal", "Nkawkaw",   "2014-02-28")
    add_acc("1071010000011", "Kwesi Appiah",        "personal", "Tema Main",
            (now - timedelta(days=20, minutes=30)).date().isoformat())
    add_acc("2061410000012", "Adom Wholesale Ltd",  "business", "Nkawkaw",   "2021-06-01")
    add_acc("2061410000013", "Adom Supplier Co",    "business", "Nkawkaw",   "2020-02-10")

    # --- Scenario 5: Structured sweep ------------------------------------
    add_acc("2061010028105", "Kofi Structured",     "personal", "Nkawkaw",   "2018-07-12")
    add_acc("2011010010001", "Mule A (structured)", "personal", "Koforidua",
            (now - timedelta(days=11)).date().isoformat())
    add_acc("2061410010002", "Mule B (structured)", "business", "Nkawkaw",
            (now - timedelta(days=4)).date().isoformat())
    add_acc("1071010010003", "Mule C (structured)", "personal", "Tema Main",
            (now - timedelta(days=2)).date().isoformat())
    add_acc("2171410010004", "Mule D (structured)", "business", "Kibi",
            (now - timedelta(days=40)).date().isoformat())

    # --- Background / noise accounts across all five branches ------------
    noise = [
        ("2061010000020", "Efua Owusu",                "personal", "Nkawkaw",   "2015-05-20"),
        ("2171010000021", "Kwame Asante",              "personal", "Kibi",      "2017-11-02"),
        ("2011010000022", "Abena Serwaa",              "personal", "Koforidua", "2020-07-19"),
        ("2061010000023", "Akosua Pokuaa",             "personal", "Nkawkaw",   "2022-09-09"),
        ("1071010000024", "Esi Appiah",                "personal", "Tema Main", "2018-04-12"),
        ("2221010000025", "Kofi Adjei",                "personal", "Aburi",     "2016-08-30"),
        ("1071010000026", "Maame Dede",                "personal", "Tema Main", "2021-01-25"),
        ("2221010000027", "Yaa Frimpong",              "personal", "Aburi",     "2023-03-14"),
        ("2061410000028", "Adom Regular Customer Ltd", "business", "Nkawkaw",   "2019-09-09"),
        ("2061410000029", "Adom Supplier Buyer Ltd",   "business", "Nkawkaw",   "2019-09-09"),
    ]
    for a in noise:
        add_acc(*a)

    # =====================================================================
    # SCENARIO 1 — Fast layering
    # =====================================================================
    add_tx("2061010000001", "2011010000002", 4800.00, now - timedelta(minutes=44))
    add_tx("2011010000002", "2171410000003", 4500.00, now - timedelta(minutes=39))
    add_tx("2171410000003", "2011010000004", 4300.00, now - timedelta(minutes=34))
    add_tx("2011010000004", "MOMO-0244123456", 200.00, now - timedelta(minutes=5),
           channel="momo_cashout")

    # =====================================================================
    # SCENARIO 2 — Legitimate business in the path
    # =====================================================================
    add_tx("2061010000010", "1071010000011", 2500.00, now - timedelta(minutes=30))
    add_tx("1071010000011", "2061410000012", 2400.00, now - timedelta(minutes=26))
    add_tx("2061410000012", "2061410000013", 2300.00, now - timedelta(minutes=20))

    # =====================================================================
    # SCENARIO 4 — Card purchase direct to a merchant
    # =====================================================================
    add_tx("2061010000001", "MERCHANT-AMAZON-UK", 1200.00,
           now - timedelta(minutes=22),
           channel="card_purchase")

    # =====================================================================
    # SCENARIO 5 — Structured sweep: 12 x GHS 400 in ~77 seconds
    # =====================================================================
    structured_victim = "2061010028105"
    structured_mules = [
        "2011010010001",
        "2061410010002",
        "1071010010003",
        "2171410010004",
    ]
    base_ts = now - timedelta(minutes=18)
    for i in range(12):
        dest = structured_mules[i % 4]
        ts = base_ts + timedelta(seconds=i * 7)
        add_tx(structured_victim, dest, 400.00, ts, channel="internal_transfer")

    # Mule D fans out to external bank
    mule_d = structured_mules[3]
    add_tx(mule_d, "EXT-CALBANK-0001", 1100.00,
           base_ts + timedelta(minutes=2, seconds=10),
           channel="interbank_transfer")

    # Mule A fans out to another GCB account
    mule_a = structured_mules[0]
    add_tx(mule_a, "2061010000020", 900.00,
           base_ts + timedelta(minutes=3),
           channel="internal_transfer")

    # =====================================================================
    # SCENARIO 6 — External bank exit (Yaw -> CAL Bank via GHIPSS)
    # =====================================================================
    add_tx("2171410000003", "EXT-CALBANK-0001", 3500.00,
           now - timedelta(minutes=23),
           channel="interbank_transfer")

    # =====================================================================
    # Adom regular history — drives the established-business safeguard
    # =====================================================================
    base = now - timedelta(days=60)
    for i in range(12):
        day = base + timedelta(days=i * 5)
        add_tx("2061410000012", "2061410000013",
               round(random.uniform(1800, 6000), 2),
               day + timedelta(hours=random.randint(1, 5)))
        add_tx("2061410000028", "2061410000012",
               round(random.uniform(200, 900), 2),
               day + timedelta(hours=random.randint(1, 5)))
        if i % 2 == 0:
            add_tx("2061410000013", "2061410000029",
                   round(random.uniform(1500, 4000), 2),
                   day + timedelta(hours=random.randint(1, 5)))

    # =====================================================================
    # Background P2P noise
    # =====================================================================
    people = [a[0] for a in noise if a[2] == "personal"]
    for _ in range(35):
        a, b = random.sample(people, 2)
        days_ago = random.uniform(1.5, 60)
        ts = now - timedelta(days=days_ago, minutes=random.randint(0, 59))
        add_tx(a, b, round(random.uniform(20, 500), 2), ts)

    # =====================================================================
    # FRAUD REPORTS
    # =====================================================================
    yaw = "2171410000003"
    fraud_reports.extend([
        {"id": "FR-001", "victim": "2061010000040", "amount": 2100.00,
         "reported_at": _iso(now - timedelta(days=45)),
         "trail_accounts": [yaw, "2011010000004"],
         "status": "closed_unrecovered"},
        {"id": "FR-002", "victim": "2171010000041", "amount": 3600.00,
         "reported_at": _iso(now - timedelta(days=30)),
         "trail_accounts": [yaw, "2011010000022"],
         "status": "closed_unrecovered"},
        {"id": "FR-003", "victim": "1071010000042", "amount": 1450.00,
         "reported_at": _iso(now - timedelta(days=20)),
         "trail_accounts": ["2011010000022"],
         "status": "closed_unrecovered"},
        {"id": "FR-004", "victim": "2221010000043", "amount": 780.00,
         "reported_at": _iso(now - timedelta(days=12)),
         "trail_accounts": ["2221010000027"],
         "status": "closed_unrecovered"},
    ])

    add_acc("2061010000040", "Prior Victim A", "personal", "Nkawkaw",   "2018-01-01")
    add_acc("2171010000041", "Prior Victim B", "personal", "Kibi",      "2018-01-01")
    add_acc("1071010000042", "Prior Victim C", "personal", "Tema Main", "2018-01-01")
    add_acc("2221010000043", "Prior Victim D", "personal", "Aburi",     "2018-01-01")

    return accounts, transactions, fraud_reports


def write():
    accounts, transactions, fraud_reports = build()
    os.makedirs(OUT, exist_ok=True)
    with open(f"{OUT}/accounts.json", "w") as f:
        json.dump(accounts, f, indent=2)
    with open(f"{OUT}/transactions.json", "w") as f:
        json.dump(transactions, f, indent=2)
    with open(f"{OUT}/fraud_reports.json", "w") as f:
        json.dump(fraud_reports, f, indent=2)


if __name__ == "__main__":
    write()
    print("Regenerated data/*.json anchored to argus_now().")
