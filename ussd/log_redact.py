"""
Redaction helpers for the USSD channel.

The chain in the form field `text` contains the user's PIN as one of its
segments. Nothing that touches the chain — audit rows, application logs,
inspector output — may contain that segment.

Two helpers:

  redact_chain(chain)
        Defensive last line. Given a "*"-joined chain like "2*1234*2061010000001",
        returns "2*****2061010000001" — every 4-6 digit segment becomes "****".

  safe_phone(phone)
        "0200000001" -> "020***0001". Returns the input unchanged for short or
        non-numeric strings, never raises.

The primary redaction is done inside the handler before anything is written or
returned; these helpers exist so that even an accidental `log.info(chain)` is
less damaging.
"""

_PIN_MIN = 4
_PIN_MAX = 6


def redact_chain(chain: str) -> str:
    """
    Mask any segment of the "*"-joined chain that could be a PIN.

    A segment is treated as a candidate PIN if it is a run of digits whose
    length is between 4 and 6 inclusive. Amounts (which may contain a decimal
    point), account numbers (13 digits), and menu choices (1-2 digits) are
    left untouched.
    """
    if not chain:
        return ""
    parts = str(chain).split("*")
    out = []
    for p in parts:
        if p.isdigit() and _PIN_MIN <= len(p) <= _PIN_MAX:
            out.append("****")
        else:
            out.append(p)
    return "*".join(out)


def safe_phone(phone: str) -> str:
    """First 3 + '***' + last 4. Returns input unchanged on anything short or
    non-numeric. Never raises."""
    if not phone:
        return ""
    s = str(phone).strip()
    if len(s) >= 7 and s.isdigit():
        return f"{s[:3]}***{s[-4:]}"
    return s


def safe_account(account_id: str) -> str:
    """13-digit account -> 206******0001. Non-13-digit input passed through
    unchanged, since we have no reliable way to mask it."""
    if not account_id:
        return ""
    s = str(account_id).strip()
    if len(s) == 13 and s.isdigit():
        return f"{s[:3]}******{s[-4:]}"
    return s
