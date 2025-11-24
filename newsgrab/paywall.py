from __future__ import annotations

"""
Heuristics to detect paywall/restricted content.
We do NOT attempt to bypass restrictions.
"""

from typing import Optional, Tuple


PAYWALL_KEYWORDS = [
    "subscribe",
    "subscription",
    "paywall",
    "members only",
    "sign in",
    "log in",
    "login to continue",
    "trial",
    "free trial",
    "metered",
    "premium",
]


def detect_paywall(markdown: Optional[str], html_text: Optional[str], status: int) -> Tuple[bool, str]:
    """Return (paywalled, reason)."""
    reason = []
    if status in (401, 402, 403, 451):
        return True, f"http_status={status}"
    text = (markdown or "") + "\n" + (html_text or "")
    lower = text.lower()
    for kw in PAYWALL_KEYWORDS:
        if kw in lower:
            reason.append(f"kw:{kw}")
            break
    # length/paragraph heuristic
    words = len((markdown or "").split())
    if words < 80:
        reason.append("short_text")
    paragraphs = (markdown or "").count("\n\n")
    if paragraphs < 2:
        reason.append("few_paragraphs")
    if reason:
        # Not strictly paywall, but mark as restricted to be safe
        return True, ",".join(reason)
    return False, ""

