from __future__ import annotations

"""
Firecrawl client wrapper with search/scrape, retry and rate limit.
Falls back to HTTP if firecrawl-py is not available.
"""

from typing import List, Dict, Any, Optional
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
import os
import requests


class FirecrawlError(Exception):
    pass


class FirecrawlClient:
    def __init__(self, api_key: str, base_url: str = "https://api.firecrawl.dev", timeout: int = 30) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": "newsgrab/0.1",
        })

        # Try to import SDK; optional
        force_http = (os.getenv("FIRECRAWL_FORCE_HTTP", "1").lower() in ("1", "true", "yes"))
        if not force_http:
            try:
                from firecrawl import FirecrawlApp  # type: ignore
                self._sdk = FirecrawlApp(api_key=api_key)
            except Exception:
                self._sdk = None
        else:
            self._sdk = None

    @retry(reraise=True, stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1.5, min=1, max=8), retry=retry_if_exception_type(Exception))
    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        if self._sdk:
            try:
                # most SDKs: search(query: str, limit?: int)
                data = self._sdk.search(query, limit=limit)  # type: ignore
            except TypeError:
                try:
                    data = self._sdk.search(query)  # type: ignore
                except TypeError:
                    # very old SDK expects one dict
                    data = self._sdk.search({"query": query, "limit": limit})  # type: ignore
            # SDK returns (items, meta) or dict with data or raw list
            if isinstance(data, tuple):
                items = data[0]
            elif isinstance(data, dict) and "data" in data:
                items = data.get("data")
            else:
                items = data
            return items or []
        # HTTP fallback
        url = f"{self.base_url}/v1/search"
        resp = self._session.post(url, json={"query": query, "limit": limit}, timeout=self.timeout)
        if resp.status_code >= 400:
            raise FirecrawlError(f"search error {resp.status_code}: {resp.text[:200]}")
        data = resp.json() or {}
        return data.get("data", [])

    @retry(reraise=True, stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1.5, min=1, max=8), retry=retry_if_exception_type(Exception))
    def scrape(self, url: str, formats: Optional[List[str]] = None, smart_wait: bool = True, screenshot: bool = False) -> Dict[str, Any]:
        fmts = formats or ["markdown", "json"] + (["screenshot"] if screenshot else [])
        if self._sdk:
            # Some SDK versions don't accept smartWait; rely on defaults
            try:
                result = self._sdk.scrape_url(url, params={"formats": fmts})  # type: ignore
            except TypeError:
                result = self._sdk.scrape_url(url, params={"formats": fmts})  # type: ignore
            return result or {}
        # HTTP fallback
        _url = f"{self.base_url}/v1/scrape"
        resp = self._session.post(_url, json={"url": url, "formats": fmts}, timeout=self.timeout)
        if resp.status_code >= 400:
            raise FirecrawlError(f"scrape error {resp.status_code}: {resp.text[:200]}")
        return resp.json() or {}
