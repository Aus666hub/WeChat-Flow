from __future__ import annotations

from typing import Optional
import requests
from bs4 import BeautifulSoup
from dateutil import parser as dateparser


def _norm(dt: Optional[str]) -> Optional[str]:
    if not dt:
        return None
    try:
        d = dateparser.parse(dt)
        if not d:
            return None
        return d.isoformat()
    except Exception:
        return None


def resolve_publish_time(url: str, timeout: int = 20) -> Optional[str]:
    # First try to parse date from URL itself (works for many media like Reuters)
    import re
    m = re.search(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)", url)
    if m:
        iso = _norm(m.group(1))
        if iso:
            return iso
    # Then attempt lightweight HTML parsing
    try:
        r = requests.get(url, timeout=timeout)
        r.raise_for_status()
    except Exception:
        return None
    try:
        soup = BeautifulSoup(r.text, "html.parser")
    except Exception:
        return None
    # common meta tags
    candidates = []
    for p in [
        ("meta", {"property": "article:published_time"}, "content"),
        ("meta", {"property": "og:published_time"}, "content"),
        ("meta", {"name": "date"}, "content"),
        ("meta", {"itemprop": "datePublished"}, "content"),
        ("meta", {"name": "pubdate"}, "content"),
    ]:
        tag = soup.find(p[0], p[1])
        if tag and tag.get(p[2]):
            candidates.append(tag.get(p[2]))
    # <time datetime>
    t = soup.find("time")
    if t and t.get("datetime"):
        candidates.append(t.get("datetime"))
    # try parse
    for c in candidates:
        iso = _norm(c)
        if iso:
            return iso
    return None
