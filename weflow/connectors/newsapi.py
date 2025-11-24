from __future__ import annotations

"""
NewsAPI 连接器（关键词检索）：
- 使用 /v2/everything 按关键词召回新闻条目，转换为 RawItem。
- 仅取近 hours 小时内的结果，按发布时间倒序。
"""

import datetime as dt
from typing import List, Optional
import requests
from urllib.parse import urlparse

from .base import RawItem


class NewsAPIFetcher:
    def __init__(self, api_key: str, endpoint: str = "https://newsapi.org/v2/everything") -> None:
        self.api_key = api_key
        self.endpoint = endpoint
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "weflow/1.0"})

    @staticmethod
    def _domain(u: str) -> str:
        try:
            return urlparse(u).netloc or "newsapi"
        except Exception:
            return "newsapi"

    def search(self, q: str, *, hours: int = 24, limit: int = 50, language: Optional[str] = None) -> List[RawItem]:
        params = {
            "q": q,
            "sortBy": "publishedAt",
            "pageSize": max(1, min(limit, 100)),
            "apiKey": self.api_key,
            # NewsAPI 支持 from/to ISO8601（UTC）
            "from": (dt.datetime.utcnow() - dt.timedelta(hours=hours)).isoformat(timespec="seconds") + "Z",
            "searchIn": "title,description,content",
        }
        if language and "," not in language:
            params["language"] = language
        r = self.session.get(self.endpoint, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        arts = data.get("articles", []) or []
        out: List[RawItem] = []
        for a in arts:
            url = a.get("url") or ""
            if not url:
                continue
            title = a.get("title") or url
            desc = a.get("description") or a.get("content") or ""
            published_at = a.get("publishedAt")
            src = a.get("source", {}).get("name") or self._domain(url)
            out.append(RawItem(source=src, url=url, title=title, published_at=published_at, summary=desc))
            if len(out) >= limit:
                break
        return out

