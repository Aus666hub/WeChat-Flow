from __future__ import annotations

from typing import List, Tuple, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed
import logging

from .config import load_settings, Settings
# Outline generation moved to second-stage job (newsgrab.enrich). Keep imports lean here.
from .models import SearchResult as ModelSearchResult, PageDoc, NotionItem, RunStats
from .firecrawl_client import FirecrawlClient  # 用于 retry/replay 场景保留
from .cleaner import extract_fields, parse_domain
from .paywall import detect_paywall
from .notion_sink import NotionSink
from .utils import RateLimiter, hash_id, safe_truncate
from .translate import translate_title_to_zh
from .pubtime import resolve_publish_time
from .raw_store import save_raw_snapshot
from .providers import SearchProvider as ProviderInterface, SearchResult as ProviderSearchResult, PageDoc as ProviderPageDoc, ScrapeProvider as ProviderScrape
from .rss_search import RssSearchProvider
from .http_scrape import HttpScrapeProvider, HttpScrapeError


logger = logging.getLogger(__name__)


def _build_queries(sources: List[str], keywords: List[str]) -> List[Tuple[str, str]]:
    qs = []
    for src in sources:
        src = src.strip()
        if not src:
            continue
        for kw in keywords:
            kw = kw.strip()
            if not kw:
                continue
            qs.append((src, f"site:{src} {kw}"))
    return qs


def _search_with_provider(
    search_provider: ProviderInterface,
    sources: List[str],
    keywords: List[str],
    since_days: int,
) -> List[ProviderSearchResult]:
    """使用统一的 SearchProvider 接口，对多个站点进行搜索。

    - 计算 UTC 基准的 since 时间（天为单位）；
    - 逐站点调用 provider.search；
    - 对单站点错误进行捕获并记录 warning，避免影响整体流程。
    """
    from datetime import datetime, timezone, timedelta
    since_dt = None
    if since_days and since_days > 0:
        now = datetime.now(timezone.utc)
        since_dt = now - timedelta(days=since_days)

    out: List[ProviderSearchResult] = []
    for site in sources or []:
        try:
            site_results = search_provider.search(
                site=site,
                keywords=keywords or [],
                since=since_dt,
                limit=100,  # 单站点上限；后续可配置化
            )
        except Exception as e:
            logger.warning("搜索站点 %s 时发生错误：%s", site, e)
            site_results = []
        out.extend(site_results)
    return out


def _page_doc_to_raw(doc: ProviderPageDoc) -> dict:
    """将 ScrapeProvider 返回的 PageDoc 转换为 cleaner.extract_fields 可消费的结构。

    - Firecrawl 时代 extract_fields 期望的键有 markdown/metadata 等，这里构造兼容的 dict；
    - metadata 中填充 title/description/datePublished 等常见字段；
    - html 填入原始 HTML，便于后续必要时做更多解析。
    """
    published = None
    if hasattr(doc, "published_at"):
        try:
            if isinstance(doc.published_at, str):
                published = doc.published_at
            elif doc.published_at:
                published = doc.published_at.isoformat()
        except Exception:
            published = None
    meta = {
        "title": getattr(doc, "title", None),
        "description": getattr(doc, "summary", None),
        "datePublished": published,
    }
    return {
        "markdown": getattr(doc, "markdown", None),
        "html": getattr(doc, "html", None),
        "metadata": meta,
    }


def run_once(*, keywords: List[str] | None = None, sources: List[str] | None = None, limit: int = 50, config_path: str | None = None, metadata_only: bool = False, zh_title: bool = False, since_days: int | None = 7, include_outline: bool = False, settings: Optional[Settings] = None, qps_override: Optional[float] = None, is_schedule: bool = False, search_provider: Optional[ProviderInterface] = None, scrape_provider: Optional[ProviderScrape] = None) -> RunStats:
    """单次运行采集和入库流水线。

    :param search_provider: 可选的搜索提供者实例（SearchProvider 抽象）。
        - 若为 None，则根据 Settings 自动构建默认的 RssSearchProvider；
        - 这样可以在不改 CLI 的前提下，将搜索阶段切换为 RSS 驱动。
    :param scrape_provider: 可选的抓取提供者实例（ScrapeProvider 抽象）。
        - 若为 None，则默认构建 HttpScrapeProvider；
        - 当前抓取层已切换为 ScrapeProvider，原 Firecrawl 抓取逻辑暂时不用（保留 429 语义）。
    """
    # per-run unique id for raw snapshot grouping
    import uuid, datetime as _dt
    run_id = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:8]
    s = settings or load_settings(config_path)
    sink = NotionSink(token=s.notion_token, database_id=s.notion_database_id, settings=s)

    # 构建抓取提供者：默认使用 HttpScrapeProvider（本地 httpx + trafilatura）
    # 注意：抓取层已切换为 ScrapeProvider 抽象，原 FirecrawlClient 抓取逻辑暂不使用，后续视情况移除。
    if scrape_provider is None:
        try:
            scrape_provider = HttpScrapeProvider(timeout=float(getattr(s, "scrape_timeout", 10.0) or 10.0))
        except Exception:
            scrape_provider = HttpScrapeProvider(timeout=10.0)
        logger.info("本次 run 使用 HttpScrapeProvider 作为抓取实现（Firecrawl 抓取暂不使用）。")

    # inputs
    sources = sources or [x.strip() for x in (s.default_sources or "").split(",") if x.strip()]
    keywords = keywords or [x.strip() for x in (s.default_keywords or "").split(",") if x.strip()]

    stats = RunStats()
    seen_hash: set[str] = set()

    # 1) 搜索阶段（已切换为 SearchProvider 抽象；抓取仍使用 Firecrawl）
    #    - 优先使用外部注入的 search_provider；若未提供，则根据 Settings 构建默认 RssSearchProvider。
    qps_val = qps_override if (qps_override is not None) else s.qps
    results: List[ModelSearchResult] = []
    prov = search_provider
    if prov is None:
        if not getattr(s, "rss_feeds", {}):
            logger.warning("rss_feeds 配置为空，本次 run 不会从 RSS 中搜索到任何文章。")
            prov = None
        else:
            prov = RssSearchProvider(rss_feeds=s.rss_feeds, timeout=float(getattr(s, "rss_timeout", 10.0) or 10.0))
            logger.info("本次 run 使用 RssSearchProvider 作为搜索实现。")
    if prov and sources:
        prov_results = _search_with_provider(prov, sources, keywords, int(since_days or 0))
        # 将 Provider 的 SearchResult 映射为 pipeline 现有的模型（以保持后续逻辑兼容）
        for pr in prov_results or []:
            try:
                # pydantic v2 优先，回落到 v1
                src_domain = getattr(pr, "source_domain", None)
                url = getattr(pr, "url", None)
                title = getattr(pr, "title", None) or (url or "")
                snippet = getattr(pr, "snippet", None)
                pdt = getattr(pr, "published_at", None)
                pstr = pdt.isoformat() if isinstance(pdt, (_dt.datetime,)) else None
                # 保存“搜索”阶段原始快照，便于排查（使用 Provider 的模型字典）
                try:
                    payload = pr.model_dump() if hasattr(pr, "model_dump") else (pr.dict() if hasattr(pr, "dict") else {})
                    save_raw_snapshot(run_id, "search", url or "", src_domain or "", None, payload, settings=s)
                except Exception:
                    pass
                results.append(
                    ModelSearchResult(
                        source=src_domain or parse_domain(url or "") or "",
                        url=url or "",
                        title=title,
                        published_at=pstr,
                        snippet=snippet,
                    )
                )
            except Exception:
                continue
    else:
        logger.warning("未提供 search_provider 或 sources 为空，本次 run 不执行搜索。")

    # 2) dedupe
    stats.total_candidates = len(results)
    unique: List[ModelSearchResult] = []
    import datetime as dt
    now = dt.datetime.utcnow()
    def _parse_iso(x: str | None):
        if not x:
            return None
        try:
            from dateutil import parser as dateparser
            return dateparser.parse(x)
        except Exception:
            return None
    import re
    def _date_from_url(u: str) -> Optional[str]:
        m = re.search(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)", u)
        return m.group(1) if m else None
    for r in results:
        h = hash_id((r.url or "") + (r.title or "") + (r.published_at or ""))
        if h in seen_hash:
            continue
        # recency filter (last N days)
        if since_days and since_days > 0:
            dt_obj = _parse_iso(r.published_at)
            if not dt_obj:
                dstr = _date_from_url(r.url)
                dt_obj = _parse_iso(dstr)
            if dt_obj:
                try:
                    # normalize to UTC naive
                    if getattr(dt_obj, 'tzinfo', None):
                        dt_obj = dt_obj.astimezone(dt.timezone.utc).replace(tzinfo=None)
                    if (now - dt_obj).total_seconds() > since_days * 86400:
                        continue
                except Exception:
                    pass
            else:
                # 无发布日期：若未启用时效筛选（since_days<=0），则放行；否则跳过
                pass
        else:
            # even when since_days is not enforced, in schedule mode apply max age if configured
            dt_obj = _parse_iso(r.published_at)
            if not dt_obj:
                dstr = _date_from_url(r.url)
                dt_obj = _parse_iso(dstr)
        # hard cap for schedule to avoid ancient articles
        try:
            max_age = getattr(s, 'max_article_age_days_for_schedule', None)
        except Exception:
            max_age = None
        if is_schedule and max_age and dt_obj:
            try:
                if getattr(dt_obj, 'tzinfo', None):
                    dt_obj = dt_obj.astimezone(dt.timezone.utc).replace(tzinfo=None)
                if (now - dt_obj).total_seconds() > max_age * 86400:
                    continue
            except Exception:
                pass
        seen_hash.add(h)
        unique.append(r)
        if len(unique) >= limit:
            break
    stats.deduped = len(unique)

    # 3) scrape concurrently (or skip if metadata_only)
    limiter = RateLimiter(qps_val)
    pages: List[PageDoc] = []
    retry_429: List[str] = []

    def _scrape_one(r: ModelSearchResult) -> PageDoc:
        """调用 ScrapeProvider 抓取，并转换为 pipeline 使用的 PageDoc。

        - 使用 RateLimiter 控制 QPS；
        - 429 时记录到 retry_429；
        - 其它错误记录 warning 并返回占位 PageDoc。
        """
        limiter.wait()
        try:
            doc = scrape_provider.scrape(r.url)
        except HttpScrapeError as e:
            # 429 视为可重放，加入 retry_429 列表
            if e.status_code == 429:
                retry_429.append(r.url)
                logger.warning("抓取 %s 返回 429，将加入重放队列。", r.url)
            else:
                logger.warning("抓取失败 url=%s status=%s error=%s", r.url, e.status_code, e)
            return PageDoc(url=r.url, domain=parse_domain(r.url), status=e.status_code or 599, title=r.title)
        except Exception as e:
            logger.warning("抓取 %s 发生异常：%s", r.url, e)
            return PageDoc(url=r.url, domain=parse_domain(r.url), status=599, title=r.title)

        # 将 Provider PageDoc 转换为 cleaner 输入，提取字段
        meta = {}
        try:
            raw = _page_doc_to_raw(doc)
            meta = extract_fields(raw) or {}
        except Exception as e:
            logger.warning("字段抽取失败 url=%s error=%s", r.url, e)

        status_val = None
        try:
            if isinstance(getattr(doc, "raw", None), dict):
                status_val = doc.raw.get("status")
        except Exception:
            status_val = None

        pub_val = meta.get("published_at")
        if not pub_val:
            try:
                if getattr(doc, "published_at", None):
                    pub_val = doc.published_at.isoformat()
            except Exception:
                pub_val = None
        if not pub_val:
            pub_val = r.published_at

        page = PageDoc(
            url=getattr(doc, "url", None) or r.url,
            domain=parse_domain(getattr(doc, "url", None) or r.url),
            status=int(status_val) if status_val is not None else 200,
            title=meta.get("title") or getattr(doc, "title", None) or r.title,
            markdown=meta.get("markdown") or getattr(doc, "markdown", None),
            html_text=getattr(doc, "html", None),
            summary=meta.get("summary") or getattr(doc, "summary", None) or r.snippet,
            published_at=pub_val,
            section=meta.get("section"),
            authors=meta.get("authors"),
            tags=[],
            screenshot_url=None,
        )
        # 保存抓取原始快照，便于排查（使用 provider 的模型字典）
        try:
            payload = doc.model_dump() if hasattr(doc, "model_dump") else (doc.dict() if hasattr(doc, "dict") else {})
            save_raw_snapshot(run_id, "scrape", page.url, page.domain, None, payload, settings=s)
        except Exception:
            pass
        return page

    if metadata_only:
        # Build minimal PageDoc from search results only
        for r in unique:
            pages.append(
                PageDoc(
                    url=r.url,
                    domain=parse_domain(r.url),
                    status=200,
                    title=r.title,
                    markdown=None,
                    html_text=None,
                    summary=r.snippet,
                    published_at=r.published_at,
                    section=None,
                    authors=None,
                    tags=[],
                    screenshot_url=None,
                )
            )
    else:
        with ThreadPoolExecutor(max_workers=max(1, s.max_concurrency)) as ex:
            futs = [ex.submit(_scrape_one, r) for r in unique]
            for fut in as_completed(futs):
                pages.append(fut.result())

    # 4) paywall & transform → notion items
    items: List[NotionItem] = []
    for p in pages:
        pay = False
        if not metadata_only:
            pay, _rs = detect_paywall(p.markdown, p.html_text, p.status)
        full_text = None if (metadata_only or pay) else p.markdown
        title_val = p.title or p.url
        if zh_title:
            title_val = translate_title_to_zh(title_val)
        # if publish time missing, try lightweight resolve
        pub_time = p.published_at
        if not pub_time:
            try:
                pub_time = resolve_publish_time(p.url)
            except Exception:
                pub_time = None
        items.append(
            NotionItem(
                title=title_val,
                source=p.domain,
                url=p.url,
                publish_time=pub_time,
                section=p.section,
                tags=p.tags or [],
                summary=safe_truncate(p.summary, 1000),
                full_text=safe_truncate(full_text, 60000),
                paywall=pay,
                screenshot_url=p.screenshot_url,
                hash=hash_id((p.url or "") + (p.title or "") + (p.published_at or "")),
            )
        )
        if pay:
            stats.paywalled += 1

    # 5) upsert into Notion
    for it in items:
        try:
            pid = sink.upsert(it)
            stats.notion_upserted += 1
            stats.created.append({
                "page_id": pid or "",
                "title": it.title,
                "url": it.url,
                "publish_time": it.publish_time or "",
                "source": it.source,
            })
            # Append visible body blocks when page currently has no children
            if pid and not sink.has_children(pid):
                sink.append_metadata_children(pid, url=it.url, source=it.source, publish_time=it.publish_time)
        except Exception as e:
            stats.failed += 1
            key = str(e)[:80]
            stats.by_error[key] = stats.by_error.get(key, 0) + 1

    # attach 429 list for scheduler replay
    try:
        stats.retry_429 = list(dict.fromkeys(retry_429))
    except Exception:
        pass
    return stats


def replay_urls(urls: List[str], *, config_path: str | None = None, metadata_only: bool = False, zh_title: bool = False, include_outline: bool = False, settings: Optional[Settings] = None, qps_override: Optional[float] = None) -> RunStats:
    """Re-scrape and ingest a fixed list of URLs. Used for 429 retry replay.
    Returns RunStats with retry_429 for any that still rate-limit.
    """
    s = settings or load_settings(config_path)
    fc = FirecrawlClient(api_key=s.firecrawl_api_key, base_url=s.firecrawl_base_url, timeout=s.timeout)
    sink = NotionSink(token=s.notion_token, database_id=s.notion_database_id, settings=s)

    stats = RunStats()
    qps_val = qps_override if (qps_override is not None) else s.qps
    limiter = RateLimiter(qps_val)
    retry_429: List[str] = []
    pages: List[PageDoc] = []

    # per-replay run id
    import uuid as _uuid, datetime as _dt
    run_id = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + _uuid.uuid4().hex[:8]

    def _scrape(u: str) -> PageDoc:
        limiter.wait()
        try:
            rsp = fc.scrape(u, formats=["markdown", "json"], smart_wait=True, screenshot=s.save_screenshot)
            status = rsp.get("statusCode") or rsp.get("status") or 200
            meta = extract_fields(rsp)
            # raw snapshot for scrape response in replay
            try:
                from .cleaner import parse_domain as _pd
                save_raw_snapshot(run_id, "scrape", u, _pd(u), None, rsp, settings=s)
            except Exception:
                pass
            return PageDoc(
                url=u,
                domain=parse_domain(u),
                status=int(status),
                title=meta.get("title") or u,
                markdown=meta.get("markdown"),
                html_text=None,
                summary=meta.get("summary"),
                published_at=meta.get("published_at"),
                section=meta.get("section"),
                authors=meta.get("authors"),
                tags=[],
                screenshot_url=None,
            )
        except Exception as e:
            if "429" in str(e):
                retry_429.append(u)
            logger.warning("replay scrape fail %s: %s", u, e)
            return PageDoc(url=u, domain=parse_domain(u), status=599, title=u)

    if metadata_only:
        pages = [PageDoc(url=u, domain=parse_domain(u), status=200, title=u, markdown=None, html_text=None, summary=None, published_at=None, section=None, authors=None, tags=[], screenshot_url=None) for u in urls]
    else:
        with ThreadPoolExecutor(max_workers=max(1, s.max_concurrency)) as ex:
            futs = [ex.submit(_scrape, u) for u in urls]
            for f in as_completed(futs):
                pages.append(f.result())

    items: List[NotionItem] = []
    for p in pages:
        pay = False
        if not metadata_only:
            pay, _ = detect_paywall(p.markdown, p.html_text, p.status)
        full_text = None if (metadata_only or pay) else p.markdown
        title_val = p.title or p.url
        if zh_title:
            title_val = translate_title_to_zh(title_val)
        pub_time = p.published_at
        if not pub_time:
            try:
                pub_time = resolve_publish_time(p.url)
            except Exception:
                pub_time = None
        items.append(
            NotionItem(
                title=title_val,
                source=p.domain,
                url=p.url,
                publish_time=pub_time,
                section=p.section,
                tags=p.tags or [],
                summary=safe_truncate(p.summary, 1000),
                full_text=safe_truncate(full_text, 60000),
                paywall=pay,
                screenshot_url=p.screenshot_url,
                hash=hash_id((p.url or "") + (p.title or "") + (p.published_at or "")),
            )
        )
    for it in items:
        try:
            pid = sink.upsert(it)
            stats.notion_upserted += 1
            stats.created.append({
                "page_id": pid or "",
                "title": it.title,
                "url": it.url,
                "publish_time": it.publish_time or "",
                "source": it.source,
            })
        except Exception as e:
            stats.failed += 1
            stats.by_error[str(e)[:80]] = stats.by_error.get(str(e)[:80], 0) + 1

    try:
        stats.retry_429 = list(dict.fromkeys(retry_429))
    except Exception:
        pass
    return stats
