"""GCB Argus reference data. Lookup tables only — no logic."""

BRANCH_CODES = {
    "206": "Nkawkaw",
    "201": "Koforidua",
    "217": "Kibi",
    "107": "Tema Main",
    "222": "Aburi",
}
BRANCH_NAME_TO_CODE = {v: k for k, v in BRANCH_CODES.items()}

CLASS_CODES = {
    "101": {"name": "Savings",  "type": "personal"},
    "141": {"name": "Business", "type": "business"},
}
TYPE_TO_CLASS = {v["type"]: k for k, v in CLASS_CODES.items()}


# ---------------------------------------------------------------------------
# account formatting — no hyphens, ever
# ---------------------------------------------------------------------------
def format_account(account_id: str) -> str:
    """
    A GCB account number is 13 plain digits, e.g. 2061010028105.
    Never insert hyphens, spaces or other separators. Returns the input as a
    string, trimmed; a well-formed id is returned unchanged.
    """
    if account_id is None:
        return ""
    return str(account_id).strip()


def is_valid_account_format(raw) -> bool:
    """True iff `raw` (after stripping spaces and hyphens) is 13 ASCII digits
    with a known branch and class code. Used by the front-end helper line."""
    if raw is None:
        return False
    s = str(raw).replace(" ", "").replace("-", "").strip()
    if len(s) != 13 or not s.isascii() or not s.isdigit():
        return False
    return s[:3] in BRANCH_CODES and s[3:6] in CLASS_CODES


def parse_account(raw: str):
    """
    Strip spaces/hyphens, then validate 13 ASCII digits with a known branch
    and class code. Returns (account_id, error_string) — error_string is None
    on success. The returned id is always plain digits; hyphens and spaces are
    accepted on input only, never echoed back.
    """
    if raw is None:
        return None, "Account number is required."
    s = str(raw).replace(" ", "").replace("-", "").strip()
    if not s.isascii() or not s.isdigit() or len(s) != 13:
        return None, "Account number must be 13 digits."
    if s[:3] not in BRANCH_CODES:
        return None, "Unknown branch code."
    if s[3:6] not in CLASS_CODES:
        return None, "Unknown account class code."
    return s, None


def branch_name(account_id: str) -> str:
    if not account_id or len(account_id) < 3:
        return "Unknown"
    return BRANCH_CODES.get(account_id[:3], "Unknown")


def class_name(account_id: str) -> str:
    if not account_id or len(account_id) < 6:
        return "Unknown"
    return CLASS_CODES.get(account_id[3:6], {}).get("name", "Unknown")


# ---------------------------------------------------------------------------
# masking — never raises, never inserts hyphens
# ---------------------------------------------------------------------------
def mask_account(account_id: str) -> str:
    """2061010000001 -> 206******0001. Never raises."""
    if account_id is None:
        return ""
    s = str(account_id).strip()
    if len(s) == 13 and s.isascii() and s.isdigit():
        return f"{s[:3]}******{s[-4:]}"
    return s


def mask_phone(phone: str) -> str:
    """0200000001 -> 020***0001. Never raises."""
    if phone is None:
        return ""
    s = str(phone).strip()
    if len(s) >= 7 and s.isascii() and s.isdigit():
        return f"{s[:3]}***{s[-4:]}"
    return s
