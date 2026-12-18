"""All thresholds and runtime switches for GCB Argus."""
import os
from datetime import datetime, timezone

# --- tracing thresholds ---
LOOKBACK_HOURS                  = 72
HOP_WINDOW_HOURS                = 6
MAX_HOPS                        = 4
MAX_NODES                       = 25

# --- rules ---
RAPID_MINUTES                   = 15
RAPID_RATIO                     = 0.8
NEW_ACCOUNT_DAYS                = 30
REPEAT_MULE_MIN_CASES           = 2
REPEAT_MULE_WINDOW_DAYS         = 90

# --- established-business safeguard ---
ESTABLISHED_MIN_AGE_DAYS        = 365
ESTABLISHED_MIN_TX              = 10
ESTABLISHED_MAX_COUNTERPARTIES  = 4

# --- auth ---
LOGIN_MAX_FAILS                 = 5
LOCKOUT_MINUTES                 = 5
IDLE_MINUTES                    = 30

# --- ranking ---
RISK_WEIGHTS = {"HIGH": 1.0, "MEDIUM": 0.7, "NONE": 0.5}


def argus_now() -> datetime:
    """
    Single source of 'now'. Tests pin ARGUS_FIXED_NOW.

    Uses LOCAL time (not UTC) because the mock data generator and all
    trace comparisons work in local wall-clock time. Mixing UTC with local
    naive timestamps caused the seeded '18 minutes ago' transfers to land
    outside the LOOKBACK_HOURS window on machines not in UTC.
    """
    fixed = os.environ.get("ARGUS_FIXED_NOW")
    if fixed:
        return datetime.fromisoformat(fixed)
    return datetime.now().replace(microsecond=0)


# ---------------------------------------------------------------------------
# UTC helpers — replace datetime.utcnow(), which Python 3.12+ deprecates.
# Kept for callers that explicitly need UTC (audit timestamps, USSD tokens).
# ---------------------------------------------------------------------------
def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_now_iso() -> str:
    return utc_now().replace(microsecond=0).isoformat()


# ---------------------------------------------------------------------------
# USSD channel (simulator)
# ---------------------------------------------------------------------------
USSD_MAX_CHARS              = 182
USSD_SESSION_TTL_SECONDS    = 90
USSD_PIN_MAX_ATTEMPTS       = 3
USSD_PIN_LOCK_MINUTES       = 15
USSD_MAX_REPORTS_PER_HOUR   = 3
USSD_AMOUNT_MAX             = 1000000
USSD_RATE_LIMIT_PER_MIN     = 30
USSD_CALLBACK_PATH          = "/ussd/callback"
USSD_SIM_PATH               = "/ussd-sim"


# ---------------------------------------------------------------------------
# Branch Desk
# ---------------------------------------------------------------------------
BRANCH_MAX_CHECKS_PER_HOUR   = 60
BRANCH_MAX_REPORTS_PER_HOUR  = 10
NAME_MATCH_RATIO             = 0.85
