from __future__ import annotations

from typing import Dict, Any, List, Optional
from dateutil import parser as dateparser
from urllib.parse import urlparse


def _first_non_empty(*vals: Optional[str]) -> Optional[str]:
    for v in vals:
        if v and str(v).strip():
            return str(v).strip()
    return None


def parse_domain(url: str) -> str:
    try:
        return urlparse(url).netloc
    except Exception:
        return ""


def normalize_time(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    try:
        dt = dateparser.parse(val)
        if not dt:
            return None
        if not dt.tzinfo:
            return dt.replace(tzinfo=None).isoformat() + "Z"
        return dt.isoformat()
    except Exception:
        return None


def extract_fields(scrape: Dict[str, Any]) -> Dict[str, Any]:
    """Extract normalized fields from Firecrawl scrape result.
    Expects keys may include: markdown, html, metadata/json with title/datePublished/author/section/description.
    """
    md = scrape.get("markdown") or scrape.get("data", {}).get("markdown")
    metadata = scrape.get("metadata") or scrape.get("data", {}).get("metadata") or {}
    json_meta = scrape.get("json") or scrape.get("data", {}).get("json") or {}
    title = _first_non_empty(
        metadata.get("title"), json_meta.get("title"), scrape.get("title"),
    )
    summary = _first_non_empty(
        metadata.get("description"), json_meta.get("description"),
    )
    published = _first_non_empty(
        metadata.get("datePublished"), metadata.get("publishedTime"), json_meta.get("datePublished"), json_meta.get("published_time"),
    )
    section = _first_non_empty(metadata.get("section"), json_meta.get("section"))
    authors = []
    for k in ("author", "authors"):
        v = metadata.get(k) or json_meta.get(k)
        if isinstance(v, str) and v.strip():
            authors.append(v.strip())
        elif isinstance(v, list):
            for it in v:
                if isinstance(it, str) and it.strip():
                    authors.append(it.strip())
    return {
        "markdown": md,
        "title": title,
        "summary": summary,
        "published_at": normalize_time(published),
        "section": section,
        "authors": authors,
    }

