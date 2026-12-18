"""
Demo subscriber registry. All data fictional.

Each entry maps a phone number to:
  * the subscriber's display name
  * a werkzeug-hashed PIN (same hashing scheme as auth.py)
  * the account(s) the number is allowed to see and report on

The demo PIN for every SIM is "1234". The simulator UI shows it only when
ARGUS_DEMO_MODE=1, and never as part of any API response.

Unregistered number to demo the rejection: 0200000004 (deliberately absent).
"""
import os

from werkzeug.security import check_password_hash, generate_password_hash

DEMO_MODE = os.environ.get("ARGUS_DEMO_MODE", "1") == "1"
DEMO_PIN = "1234"

# Hash once at import time; every demo SIM shares the same demo PIN.
_PIN_HASH = generate_password_hash(DEMO_PIN, method="pbkdf2:sha256")


REGISTRY = {
    # Scenario 1: Ama Boateng, victim of the fast-layering trail.
    # Outgoing transfer GHS 4,800.00 (TX to Kojo Mensah).
    "0200000001": {
        "name": "Ama Boateng",
        "pin_hash": _PIN_HASH,
        "accounts": ["2061010000001"],
    },
    # Scenario 2: Nana Yeboah, victim of the legitimate-business-in-path trail.
    # Outgoing transfer GHS 2,500.00 (TX to Kwesi Appiah).
    "0200000002": {
        "name": "Nana Yeboah",
        "pin_hash": _PIN_HASH,
        "accounts": ["2061010000010"],
    },
    # Scenario 3: Efua Owusu, no suspicious outgoing transfer. Use this SIM to
    # demo a reported amount that matches nothing — the case is created with
    # status "Needs triage" and no trail.
    "0200000003": {
        "name": "Efua Owusu",
        "pin_hash": _PIN_HASH,
        "accounts": ["2061010000020"],
    },
    # 0200000004 is deliberately absent, to demo the "not registered" rejection.
}


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def get_subscriber(phone):
    """Return the subscriber dict for a phone, or None."""
    if not phone:
        return None
    return REGISTRY.get(str(phone).strip())


def verify_pin(phone, pin):
    """Constant-time PIN check via werkzeug. Returns False for unknown phone."""
    sub = REGISTRY.get(str(phone).strip() if phone else "")
    if not sub:
        return False
    if not isinstance(pin, str) or not pin:
        return False
    return check_password_hash(sub["pin_hash"], pin)


def owns_account(phone, account_id):
    """True iff the phone is allowed to see/report on this account."""
    sub = REGISTRY.get(str(phone).strip() if phone else "")
    if not sub:
        return False
    return str(account_id) in sub["accounts"]


def list_sims_for_ui():
    """
    Data for the simulator's SIM picker. Includes the unregistered demo SIM so
    the UI can show the rejection path. Does NOT include any PIN material.
    """
    subs = [
        {"phone": p, "name": v["name"]}
        for p, v in REGISTRY.items()
    ]
    subs.append({"phone": "0200000004", "name": "Unregistered SIM"})
    return subs
