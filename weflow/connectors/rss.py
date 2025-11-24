from __future__ import annotations

"""
RSS 连接器：
- 使用 feedparser 解析 RSS/Atom 源，输出统一的 RawItem 列表。
- 仅抓取近 `hours` 小时内的内容，并按 `limit` 截断。

注意：部分源可能无 pubDate，或返回403/重定向；本模块做了失败兜底与过滤。
"""

import datetime as dt
from typing import List, Optional

import feedparser  # type: ignore

from .base import RawItem


def _within_hours(published: Optional[dt.datetime], hours: int) -> bool:
    if not published:
        return True
    return (dt.datetime.utcnow() - published).total_seconds() <= hours * 3600


def _to_iso8601(p: Optional[dt.struct_time]) -> Optional[str]:
    if not p:
        return None
    try:
        return dt.datetime(*p[:6], tzinfo=dt.timezone.utc).isoformat()
    except Exception:
        return None


class RSSFetcher:
    """通用 RSS 抓取器。

    参数：
    - name: 源名称（写入 RawItem.source）
    - url: RSS 链接
    """

    def __init__(self, name: str, url: str) -> None:
        self.name = name
        self.url = url

    def fetch(self, *, limit: int = 50, hours: int = 24) -> List[RawItem]:
        feed = feedparser.parse(self.url)
        items: List[RawItem] = []
        for entry in feed.entries:
            link = getattr(entry, "link", None) or ""
            title = getattr(entry, "title", None) or link
            published_parsed = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
            iso_time = _to_iso8601(published_parsed)
            published_dt = None
            if published_parsed:
                try:
                    published_dt = dt.datetime(*published_parsed[:6])
                except Exception:
                    published_dt = None

            if not _within_hours(published_dt, hours):
                continue

            summary = getattr(entry, "summary", None)
            items.append(RawItem(source=self.name, url=link, title=title, published_at=iso_time, summary=summary))

            if len(items) >= limit:
                break
        return items

