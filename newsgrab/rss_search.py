from __future__ import annotations

"""
基于 RSS 的搜索实现：RssSearchProvider
---------------------------------------
本模块提供一个基于 RSS/Atom 源的“搜索提供者”，用于替代/补充现有的搜索方式。

说明：
- 只依赖配置中的 rss_feeds（按站点域名划分的 RSS 列表）与 rss_timeout；
- 提供简单的内存级缓存，避免同一进程内对同一 feed 频繁重复请求；
- 提供命令行测试入口，便于快速验证搜索效果；
- 不修改现有 pipeline/schedule/cli 行为，后续可以按需接入。
"""

# 标准库
import logging
import time
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

# 第三方库
import httpx  # 用于请求 RSS 源
import feedparser  # 用于解析 RSS/Atom feed

# 项目内部模块
from .providers import SearchResult, SearchProvider  # 统一的搜索结果模型和接口
from .config import load_settings, Settings  # 加载全局配置


logger = logging.getLogger(__name__)


class RssSearchProvider(SearchProvider):
    """基于 RSS 源实现的搜索 Provider。

    作用：
    - 根据站点域名（site）查找对应的 RSS/Feed 列表；
    - 逐个拉取 RSS 内容（带简单的内存缓存，避免重复请求）；
    - 对 RSS 条目进行时间过滤与关键词过滤；
    - 将结果统一转换为 SearchResult 列表返回。
    """

    def __init__(
        self,
        rss_feeds: Dict[str, List[str]],
        timeout: float = 10.0,
        cache_ttl_seconds: int = 300,
    ) -> None:
        """构造函数。

        :param rss_feeds: 配置好的 RSS 源字典，key 为站点域名，value 为该站点对应的 RSS URL 列表。
        :param timeout: 读取 RSS 时的 HTTP 请求超时时间（秒）。
        :param cache_ttl_seconds: 本地内存缓存的有效时间（秒），用于避免同一轮中对同一个 feed 多次请求。
        """
        self.rss_feeds = rss_feeds or {}
        self.timeout = float(timeout)
        self.cache_ttl_seconds = int(cache_ttl_seconds)
        # 简单的内存缓存：{feed_url: {"fetched_at": float, "entries": List[feedparser.FeedParserDict]}}
        # 目的：避免短时间内对同一 feed 重复 HTTP 请求，降低负载与延迟。
        self._cache: Dict[str, Dict[str, object]] = {}
        # 设置一个较通用的 UA，避免部分源返回 401/403
        self._client = httpx.Client(
            timeout=self.timeout,
            follow_redirects=True,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; NewsgrabBot/0.2; +https://example.invalid)",
                "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
            },
        )
        self._logger = logging.getLogger(__name__)

    def _fetch_feed(self, feed_url: str) -> List[feedparser.FeedParserDict]:
        """内部方法：读取并解析单个 RSS/Atom 源，带简单内存缓存。

        :param feed_url: RSS/Feed 的完整 URL。
        :return: 解析后的条目列表（entries）。
        """
        # 1) 检查缓存是否有效
        now = time.time()
        cached = self._cache.get(feed_url)
        if cached and isinstance(cached.get("fetched_at"), (int, float)):
            if now - float(cached["fetched_at"]) < self.cache_ttl_seconds:
                entries = cached.get("entries") or []
                if isinstance(entries, list):
                    return entries  # 命中缓存，直接返回

        # 2) 发起 HTTP 请求获取 RSS 文本
        try:
            resp = self._client.get(feed_url)
        except httpx.RequestError as e:
            self._logger.warning("RSS 请求失败 url=%s error=%s", feed_url, e)
            return []
        if resp.status_code != 200:
            self._logger.warning("RSS 状态码异常 code=%s url=%s", resp.status_code, feed_url)
            return []

        text = resp.text or ""

        # 3) 使用 feedparser 解析 RSS/Atom 内容
        try:
            parsed = feedparser.parse(text)
            entries = list(getattr(parsed, "entries", []) or [])
        except Exception as e:
            self._logger.warning("RSS 解析失败 url=%s error=%s", feed_url, e)
            return []

        # 4) 写入缓存并返回
        self._cache[feed_url] = {"fetched_at": now, "entries": entries}
        return entries

    def search(
        self,
        site: str,
        keywords: List[str],
        since: Optional[datetime] = None,
        limit: int = 20,
    ) -> List[SearchResult]:
        """根据站点域名和关键词，从预先配置好的 RSS 源中搜索文章。

        :param site: 站点域名，例如 "reuters.com"。
        :param keywords: 关键词列表，例如 ["NVIDIA", "TSMC"]。
        :param since: 可选的时间起点，只保留该时间之后的文章（如果 RSS 提供了发布时间）。
        :param limit: 返回结果数量上限。
        :return: 统一的 SearchResult 列表。
        """
        feed_urls = self.rss_feeds.get(site, [])
        if not feed_urls:
            # 未配置该站点的 RSS 源，直接返回空列表
            return []

        # 关键词小写化，进行不区分大小写匹配
        kw_lowers = [k.lower() for k in (keywords or []) if k]

        # 结果容器与去重集合
        results: List[SearchResult] = []
        seen_urls = set()

        for feed_url in feed_urls:
            entries = self._fetch_feed(feed_url)
            if not entries:
                continue

            for entry in entries:
                # 读取基础字段：链接、标题、摘要
                try:
                    url = getattr(entry, "link", None) or entry.get("link")  # type: ignore[assignment]
                except Exception:
                    url = None
                if not url:
                    continue
                if url in seen_urls:
                    continue

                title = None
                try:
                    title = getattr(entry, "title", None) or entry.get("title")  # type: ignore[assignment]
                except Exception:
                    title = None
                summary = None
                # 有些 RSS 用 description
                try:
                    summary = (
                        getattr(entry, "summary", None)
                        or entry.get("summary")
                        or getattr(entry, "description", None)
                        or entry.get("description")
                    )  # type: ignore[assignment]
                except Exception:
                    summary = None

                # 发布时间解析：
                # - 优先使用 published_parsed 或 updated_parsed（struct_time）
                # - 失败或缺失则置为 None
                published_at: Optional[datetime] = None
                try:
                    st = getattr(entry, "published_parsed", None) or entry.get("published_parsed")  # type: ignore[assignment]
                    if not st:
                        st = getattr(entry, "updated_parsed", None) or entry.get("updated_parsed")  # type: ignore[assignment]
                    if st:
                        # 将 struct_time 转为 UTC 时间
                        ts = time.mktime(st)
                        published_at = datetime.fromtimestamp(ts, tz=timezone.utc)
                except Exception:
                    published_at = None

                # 时间过滤：如果 since 存在并且该条有发布时间，则只保留 since 之后的条目
                if since and published_at:
                    try:
                        if published_at < since:
                            continue
                    except Exception:
                        pass

                # 关键词过滤：keywords 为空则不过滤；否则任一关键词命中即可
                text = f"{title or ''} {summary or ''}".lower()
                if kw_lowers and not any(kw in text for kw in kw_lowers):
                    continue

                seen_urls.add(url)
                results.append(
                    SearchResult(
                        url=url,
                        title=title or None,
                        snippet=summary or None,
                        source_domain=site,
                        published_at=published_at,
                    )
                )

        # 排序：按发布时间降序；无发布时间的排后
        def _sort_key(item: SearchResult):
            if item.published_at is None:
                return (0, datetime.min.replace(tzinfo=timezone.utc))
            return (1, item.published_at)

        results.sort(key=_sort_key, reverse=True)
        return results[: max(0, int(limit))]


def main() -> None:
    """命令行测试入口：
    从指定站点的 RSS 源中拉取并筛选文章，打印结果用于快速验证。
    """
    import argparse

    parser = argparse.ArgumentParser(description="Test RssSearchProvider with a single site.")
    parser.add_argument("--site", required=True, help="站点域名，例如 reuters.com 或 www.ft.com")
    parser.add_argument("--keywords", default="", help="以逗号分隔的关键词列表，例如 'NVIDIA,TSMC'")
    parser.add_argument("--since-days", type=int, default=3, help="时间窗口（最近多少天）")
    parser.add_argument("--limit", type=int, default=10, help="返回结果数量上限")
    parser.add_argument("--config", default=None, help="可选的 config.yaml 路径")
    args = parser.parse_args()

    # 1. 加载配置
    settings: Settings = load_settings(args.config)

    # 2. 构造 Provider（使用 Settings 中的 rss_feeds 与 rss_timeout）
    provider = RssSearchProvider(
        rss_feeds=settings.rss_feeds,
        timeout=float(getattr(settings, "rss_timeout", 10.0) or 10.0),
    )

    # 3. 解析关键词列表
    if args.keywords.strip():
        keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    else:
        keywords = []

    # 4. 计算 since（UTC）
    since: Optional[datetime] = None
    if args.since_days and args.since_days > 0:
        now = datetime.now(timezone.utc)
        since = now - timedelta(days=args.since_days)

    # 5. 搜索并打印
    results = provider.search(site=args.site, keywords=keywords, since=since, limit=args.limit)

    print(f"共找到 {len(results)} 条结果：")
    for idx, item in enumerate(results, start=1):
        print("-" * 40)
        print(f"[{idx}] 标题: {item.title}")
        print(f"    链接: {item.url}")
        print(f"    来源: {item.source_domain}")
        print(f"    发布时间: {item.published_at}")
        if item.snippet:
            snip = item.snippet.replace("\n", " ")
            snip = snip[:100] + ("..." if len(snip) > 100 else "")
            print(f"    摘要: {snip}")


if __name__ == "__main__":
    main()
