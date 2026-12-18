"""
compare_names(entered, holder) -> "match" | "partial" | "mismatch"

The Branch Desk compares the name the customer gave (as stated by the
officer) against the account holder's name on record. The holder's name is
never returned or logged. The comparison is tolerant:

  * NFKD normalise, strip diacritics, casefold, split on whitespace
  * punctuation removed (apostrophes, hyphens, periods)
  * a token matches if it is equal, or a single-letter initial of the other
    side's token, or difflib ratio >= NAME_MATCH_RATIO

Rules:
  match     every token of the entered name matches a holder token AND at
            least two tokens matched (or the holder name is a single token)
  partial   at least one token matched, but not all
  mismatch  no token matched

Word order is ignored. Never returns or logs the holder's name.
"""
import difflib
import re
import unicodedata

from config import NAME_MATCH_RATIO


_WORD_SPLIT = re.compile(r"\s+")
_NON_WORD = re.compile(r"[^a-z0-9 ]+", re.UNICODE)


def _normalise(s):
    """Return the list of cleaned lowercase tokens for a name."""
    if not s:
        return []
    # NFKD normalise and strip combining marks
    s = unicodedata.normalize("NFKD", str(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.casefold()
    # replace anything that isn't a letter/digit/space with a space
    s = _NON_WORD.sub(" ", s)
    return [tok for tok in _WORD_SPLIT.split(s) if tok]


def _tokens_match(a, b):
    if a == b:
        return True
    # single-letter initial on either side
    if len(a) == 1 and b.startswith(a):
        return True
    if len(b) == 1 and a.startswith(b):
        return True
    # typo tolerance
    return difflib.SequenceMatcher(a=a, b=b).ratio() >= NAME_MATCH_RATIO


def compare_names(entered, holder):
    """
    Returns "match", "partial" or "mismatch". Never raises, never leaks the
    holder's name.
    """
    e_tokens = _normalise(entered)
    h_tokens = _normalise(holder)

    if not e_tokens or not h_tokens:
        return "mismatch"

    matched = 0
    for et in e_tokens:
        if any(_tokens_match(et, ht) for ht in h_tokens):
            matched += 1

    if matched == 0:
        return "mismatch"
    if matched == len(e_tokens) and (matched >= 2 or len(h_tokens) == 1):
        return "match"
    if matched == len(e_tokens) and len(h_tokens) == len(e_tokens):
        # single token each side, equal — treat as match
        return "match"
    return "partial"
