"""
Back-compat shim. The real implementation lives in matching.py so that staff,
USSD, and Branch Desk all share one matcher.
"""
from matching import (                     # noqa: F401
    match_disputed_transfers,
    normalize_amount_check,
    to_pesewas,
    from_pesewas,
)
