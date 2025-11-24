from __future__ import annotations

"""
Notion adapter to fetch recent pages and map them into ContentItemLite for hotspot analysis.
This module reuses NotionSink's property alias detection to avoid hardcoding column names.
"""

from typing import List, Optional, Sequence, Tuple
from datetime import datetime, timedelta
import logging

from notion_client import Client

from .config import Settings
from .notion_sink import NotionSink, TITLE_CAND, URL_CAND, SOURCE_CAND, PUBLISH_CAND, TAGS_CAND, SUMMARY_CAND, SECTION_CAND
from .cleaner import parse_domain
from .pubtime import resolve_publish_time
from .hotspots import ContentItemLite


logger = logging.getLogger(__name__)


def _extract_text(rich: list) -> str:
    return "".join([x.get("plain_text", "") for x in (rich or [])])


def fetch_recent_pages_from_notion(
    settings: Settings,
    since_days: int,
    sources_filter: Optional[Sequence[str]] = None,
    page_limit: int = 100,
) -> List[dict]:
    """Fetch recent pages from Notion DB using PublishTime if available; fallback to created_time.

    Returns raw Notion page objects. Logs warnings instead of raising on errors.
    """
    cli = Client(auth=settings.notion_token, notion_version="2022-06-28")
    sink = NotionSink(settings.notion_token, settings.notion_database_id, settings=settings)
    props = cli.databases.retrieve(settings.notion_database_id).get("properties", {})
    pub_prop_name, pub_meta = sink._find_prop(PUBLISH_CAND, expected_type="date")
    cutoff = (datetime.utcnow() - timedelta(days=max(0, int(since_days)))).isoformat()

    payload = {
        "database_id": settings.notion_database_id,
        "page_size": max(1, min(int(page_limit), 100))
    }
    if pub_prop_name:
        payload["filter"] = {"property": pub_prop_name, "date": {"on_or_after": cutoff}}
        payload["sorts"] = [{"property": pub_prop_name, "direction": "descending"}]
    else:
        payload["filter"] = {"timestamp": "created_time", "created_time": {"on_or_after": cutoff}}
        payload["sorts"] = [{"timestamp": "created_time", "direction": "descending"}]

    pages: List[dict] = []
    try:
        start = None
        while True:
            req = dict(payload)
            if start:
                req["start_cursor"] = start
            resp = cli.databases.query(**req)
            results = resp.get("results", [])
            pages.extend(results)
            if not resp.get("has_more"):
                break
            start = resp.get("next_cursor")
            if len(pages) >= page_limit:
                break
    except Exception as e:
        logger.warning("fetch_recent_pages_from_notion failed: %s", e)
        return []

    # Optional sources filter applied later after mapping (needs source_name resolution)
    return pages[:page_limit]


def map_page_to_content_item(page: dict, sink: NotionSink, settings: Settings) -> Optional[ContentItemLite]:
    """Map a Notion page to ContentItemLite using NotionSink alias detection.
    Returns None if required fields (title) are missing.
    """
    pid = page.get("id") or ""
    pr = page.get("properties", {})

    # title
    title_prop, _ = sink._find_prop(TITLE_CAND, expected_type="title")
    title = ""
    if title_prop and pr.get(title_prop, {}).get("type") == "title":
        title = _extract_text(pr.get(title_prop, {}).get("title", []))
    if not title:
        # try best-effort fallback: first title-type property
        for k, v in pr.items():
            if v.get("type") == "title":
                title = _extract_text(v.get("title", []))
                if title:
                    break
    if not title:
        return None

    # url
    url_prop, url_meta = sink._find_prop(URL_CAND)
    url = None
    if url_prop:
        if pr.get(url_prop, {}).get("type") == "url":
            url = pr.get(url_prop, {}).get("url")
        elif pr.get(url_prop, {}).get("type") == "rich_text":
            url = _extract_text(pr.get(url_prop, {}).get("rich_text", []))

    # source name
    source_prop, _ = sink._find_prop(SOURCE_CAND)
    source_name = None
    if source_prop and pr.get(source_prop, {}).get("type") == "rich_text":
        source_name = _extract_text(pr.get(source_prop, {}).get("rich_text", [])) or None
    if not source_name and url:
        source_name = parse_domain(url) or None
    if not source_name:
        source_name = "unknown"

    # source type: v0.1 default web
    source_type = "web"

    # summary: Summary or Outline
    summary_prop, _ = sink._find_prop(SUMMARY_CAND)
    summary = None
    if summary_prop and pr.get(summary_prop, {}).get("type") == "rich_text":
        summary = _extract_text(pr.get(summary_prop, {}).get("rich_text", [])) or None
    if not summary:
        # try outline property if exists
        outline_name, _ = sink._find_prop(["大纲", "Outline"])  # type: ignore
        if outline_name and pr.get(outline_name, {}).get("type") == "rich_text":
            summary = _extract_text(pr.get(outline_name, {}).get("rich_text", [])) or None

    # tags: Tags multi_select, also add Section/select if present
    tags: List[str] = []
    tags_prop, tag_meta = sink._find_prop(TAGS_CAND)
    if tags_prop:
        t = pr.get(tags_prop, {})
        if t.get("type") == "multi_select":
            tags.extend([x.get("name") for x in t.get("multi_select", []) if x.get("name")])
        elif t.get("type") == "rich_text":
            val = _extract_text(t.get("rich_text", []))
            if val:
                tags.append(val)
    sec_prop, sec_meta = sink._find_prop(SECTION_CAND)
    if sec_prop:
        s = pr.get(sec_prop, {})
        if s.get("type") == "select":
            name = (s.get("select") or {}).get("name")
            if name:
                tags.append(name)

    # publish time
    pub_time = None
    pub_prop, _ = sink._find_prop(PUBLISH_CAND, expected_type="date")
    if pub_prop:
        d = pr.get(pub_prop, {}).get("date") or {}
        pub_time = d.get("start")
        if pub_time:
            try:
                pub_time = datetime.fromisoformat(pub_time.replace("Z", "+00:00"))
            except Exception:
                pub_time = None
    if not pub_time and url:
        try:
            iso = resolve_publish_time(url)
            if iso:
                pub_time = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except Exception:
            pub_time = None

    # fetch_time: created_time
    fetch_time = None
    ct = page.get("created_time")
    if ct:
        try:
            fetch_time = datetime.fromisoformat(ct.replace("Z", "+00:00"))
        except Exception:
            fetch_time = None

    # source priority
    sp = settings.source_weights.get(source_name, settings.source_weight_default)
    try:
        sp = float(sp)
    except Exception:
        sp = 1.0

    return ContentItemLite(
        id=pid,
        source_type=source_type,
        source_name=source_name,
        source_priority=sp,
        title=title,
        summary=summary,
        tags=tags,
        publish_time=pub_time,
        fetch_time=fetch_time,
    )

