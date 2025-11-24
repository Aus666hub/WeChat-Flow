from __future__ import annotations

from typing import List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import json
import logging

from weflow.llm.openai_provider import OpenAIChatProvider
from weflow.llm.provider import LLMRequest
from weflow.platforms.notion.client import NotionClient as WFNotion

from .notion_sink import NotionSink
from .paywall import detect_paywall
from .firecrawl_client import FirecrawlClient
from .config import load_settings, Settings
from .cleaner import extract_fields
from .models import EnrichReport


logger = logging.getLogger(__name__)


OUTLINE_PROP_CANDS = ["大纲", "Outline"]


def _gen_outline(provider: OpenAIChatProvider, *, title: str, url: str, source: str | None, publish_time: str | None, markdown: Optional[str], paywall: bool) -> Dict[str, Any]:
    preface = (
        "基于公开信息自动生成，需人工核实。" if paywall or not markdown else ""
    )
    context = markdown or ""
    prompt = (
        "请基于给定的新闻信息生成一个简明大纲，输出 JSON 对象：\n"
        "{\"summary\":\"≤80字摘要\", \"bullets\":[\"要点1\",\"要点2\",…], \"tags\":[\"标签\",…]}\n"
        "要求：\n- 4-6条要点，每条≤28字；\n- 保持中立与事实；\n- 若正文为空，仅基于标题/来源/链接生成保守要点；\n- 标签3-5个。\n"
        f"标题：{title}\n来源：{source or ''}\n发布时间：{publish_time or ''}\n链接：{url}\n正文（可为空）：\n{context}\n"
    )
    req = LLMRequest(system_prompt="你是一名严谨的中文新闻编辑。", user_prompt=prompt, temperature=0.3, json_response=True)
    txt = provider.generate(req).text.strip()
    try:
        data = json.loads(txt)
    except Exception:
        # 尝试提取JSON主体
        try:
            import re

            m = re.search(r"\{[\s\S]*\}$", txt)
            data = json.loads(m.group(0)) if m else {}
        except Exception:
            data = {}
    return {
        "summary": (preface + " " + (data.get("summary") or "")).strip(),
        "bullets": data.get("bullets") or [],
        "tags": data.get("tags") or [],
    }


def enrich_latest(count: int = 10) -> List[Dict[str, Any]]:
    s = load_settings()
    wf = WFNotion(s.notion_token)
    sink = NotionSink(s.notion_token, s.notion_database_id)
    fc = FirecrawlClient(api_key=s.firecrawl_api_key, base_url=s.firecrawl_base_url, timeout=s.timeout)

    # LLM provider (DeepSeek via OpenAI-compatible)
    import os as _os
    try:
        from weflow.config import get_settings as _wf_settings
        _wf = _wf_settings()
        api_key = _wf.llm.openai_api_key or _os.getenv("OPENAI_API_KEY")
        model = _wf.llm.openai_model or _os.getenv("OPENAI_MODEL", "deepseek-chat")
        base = _wf.llm.openai_base_url or _os.getenv("OPENAI_BASE_URL")
    except Exception:
        api_key = _os.getenv("OPENAI_API_KEY")
        model = _os.getenv("OPENAI_MODEL", "deepseek-chat")
        base = _os.getenv("OPENAI_BASE_URL")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not set for LLM")
    if not base:
        _os.environ.setdefault("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
    provider = OpenAIChatProvider(api_key=api_key, model=model)

    # list latest pages
    data = wf.query_database(s.notion_database_id, page_size=count, sorts=[{"timestamp": "last_edited_time", "direction": "descending"}])
    updated: List[Dict[str, Any]] = []
    for page in data.get("results", []):
        pid = page.get("id")
        pr = page.get("properties", {})
        # title
        title = ""
        title_prop = None
        for k, v in pr.items():
            if v.get("type") == "title":
                title_prop = k
                title = "".join([x.get("plain_text", "") for x in v.get("title", [])])
                break
        # url property
        url = None
        for k, v in pr.items():
            if v.get("type") == "url":
                url = v.get("url")
                break
        if not url:
            # try rich_text property that contains URL keywords
            for k, v in pr.items():
                if v.get("type") == "rich_text" and ("url" in k.lower() or "网址" in k.lower()):
                    url = "".join([x.get("plain_text", "") for x in v.get("rich_text", [])])
                    break
        source = None
        if pr.get("Source | 来源", {}).get("type") == "rich_text":
            source = "".join([x.get("plain_text", "") for x in pr.get("Source | 来源", {}).get("rich_text", [])])
        publish_time = None
        if pr.get("PublishTime | 发布时间", {}).get("type") == "date":
            d = pr.get("PublishTime | 发布时间", {}).get("date") or {}
            publish_time = d.get("start")

        if not url:
            continue

        # Skip if outline property already present
        outline_name, _ = sink._find_prop(["大纲", "Outline"])
        if outline_name:
            exists = pr.get(outline_name)
            if exists and exists.get("type") in ("rich_text", "title"):
                if exists.get("rich_text") or exists.get("title"):
                    continue

        # Try scrape public markdown; detect paywall
        markdown = None
        pay = False
        try:
            rsp = fc.scrape(url, formats=["markdown", "json"], smart_wait=True, screenshot=False)
            status = rsp.get("statusCode") or 200
            meta = extract_fields(rsp)
            markdown = meta.get("markdown")
            pay, _rs = detect_paywall(markdown, None, int(status))
        except Exception as e:
            logger.warning("scrape for outline failed %s: %s", url, e)
            pay = True
            markdown = None

        # LLM generate
        out = _gen_outline(provider, title=title or url, url=url, source=source, publish_time=publish_time, markdown=markdown, paywall=pay)

        # write outline to property and append outline blocks
        try:
            # property "大纲" as rich_text
            if outline_name:
                sink.cli.pages.update(page_id=pid, properties={outline_name: {"rich_text": [{"text": {"content": out.get("summary") or ""}}]}})
            # append blocks
            blocks = []
            blocks.append({"object": "block", "type": "heading_2", "heading_2": {"rich_text": [{"type": "text", "text": {"content": "自动大纲（LLM）"}}]}})
            if out.get("summary"):
                blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {"content": out.get("summary")}}]}})
            for b in out.get("bullets", [])[:6]:
                blocks.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": str(b)}}]}})
            try:
                sink.cli.blocks.children.append(pid, children=blocks)  # type: ignore
            except Exception:
                pass
            updated.append({"page_id": pid, "title": title or url, "url": url})
        except Exception as e:
            logger.error("outline write failed %s: %s", pid, e)

    return updated


def list_pages_needing_outline(db_id: str, limit: int = 50, since_days: int | None = None, source_filter: Optional[List[str]] = None, settings: Optional[Settings] = None) -> List[Dict[str, Any]]:
    """Return Notion pages that likely need an outline.
    Heuristic: property "大纲/Outline" is missing or empty. Optional filter by recent days and source domain.
    """
    s = settings or load_settings()
    wf = WFNotion(s.notion_token)
    cli = wf  # use wrapper to query DB
    # fetch more to allow filtering; cap at 3x
    fetch_n = max(1, min(limit * 3, 200))
    data = wf.query_database(db_id, page_size=fetch_n, sorts=[{"timestamp": "last_edited_time", "direction": "descending"}])
    sink = NotionSink(s.notion_token, db_id)
    outline_name, _ = sink._find_prop(["大纲", "Outline"])  # best-effort
    res: List[Dict[str, Any]] = []
    import datetime as dt
    import re
    def _parse_iso(x: str | None):
        if not x:
            return None
        try:
            from dateutil import parser as dateparser
            return dateparser.parse(x)
        except Exception:
            return None
    for it in data.get("results", []):
        pid = it.get("id")
        pr = it.get("properties", {})
        # URL
        url = None
        for name, meta in pr.items():
            if meta.get("type") == "url":
                url = meta.get("url")
                break
        if not url:
            for name, meta in pr.items():
                if meta.get("type") == "rich_text" and ("url" in name.lower() or "网址" in name.lower()):
                    url = "".join([x.get("plain_text", "") for x in meta.get("rich_text", [])])
                    break
        if not url:
            continue
        # source filter
        if source_filter:
            from urllib.parse import urlparse
            dom = (urlparse(url).netloc or "").split(":")[0]
            if dom not in source_filter:
                continue
        # since_days filter on publish time if available
        if since_days and since_days > 0:
            pub = None
            for name, meta in pr.items():
                if meta.get("type") == "date" and ("publish" in name.lower() or "发布时间" in name.lower()):
                    pub = (meta.get("date") or {}).get("start")
                    break
            if pub:
                dt_obj = _parse_iso(pub)
                if dt_obj:
                    now = dt.datetime.utcnow()
                    if getattr(dt_obj, 'tzinfo', None):
                        dt_obj = dt_obj.astimezone(dt.timezone.utc).replace(tzinfo=None)
                    if (now - dt_obj).total_seconds() > since_days * 86400:
                        continue
        # outline property state
        needs = True
        if outline_name and pr.get(outline_name, {}).get("type") in ("rich_text", "title"):
            seg = pr.get(outline_name, {}).get(pr.get(outline_name, {}).get("type"), [])
            txt = "".join([x.get("plain_text", "") for x in seg]) if isinstance(seg, list) else ""
            if txt.strip():
                needs = False
        if needs:
            # minimal page ref
            res.append({"id": pid, "url": url})
        if len(res) >= limit:
            break
    return res


def enrich_outlines_for_pages(pages: List[Dict[str, Any]], settings: Optional[Settings] = None, *, batch_size: Optional[int] = None, retry_max: Optional[int] = None) -> EnrichReport:
    """Batch-generate outlines for given pages.
    Pages: list of {id, url} minimally; will fetch additional properties as needed.
    """
    s = settings or load_settings()
    sink = NotionSink(s.notion_token, s.notion_database_id)
    fc = FirecrawlClient(api_key=s.firecrawl_api_key, base_url=s.firecrawl_base_url, timeout=s.timeout)
    # LLM provider
    import os as _os
    # Prefer Settings for LLM config; fall back to env and weflow if missing
    api_key = getattr(s, "openai_api_key", None) or _os.getenv("OPENAI_API_KEY")
    model = getattr(s, "openai_model", None) or _os.getenv("OPENAI_MODEL", "deepseek-chat")
    base = getattr(s, "openai_base_url", None) or _os.getenv("OPENAI_BASE_URL")
    if not base:
        try:
            from weflow.config import get_settings as _wf_settings
            _wf = _wf_settings()
            base = _wf.llm.openai_base_url or base
            api_key = api_key or _wf.llm.openai_api_key
            model = model or _wf.llm.openai_model
        except Exception:
            pass
    if api_key and not base:
        base = "https://api.deepseek.com/v1"
    if base:
        _os.environ.setdefault("OPENAI_BASE_URL", base)
    provider = OpenAIChatProvider(api_key=api_key, model=model) if api_key else None

    rep = EnrichReport()
    rep.total = len(pages)
    if not provider:
        return rep

    outline_name, _ = sink._find_prop(["大纲", "Outline"])

    def _process_one(ref: Dict[str, Any]) -> Dict[str, Any]:
        pid = ref.get("id")
        url = ref.get("url")
        max_try = max(1, int(retry_max if (retry_max is not None) else (getattr(s, "outline_retry_max", 2) or 2)))
        for attempt in range(1, max_try + 1):
            try:
                page = sink.cli.pages.retrieve(pid)
                pr = page.get("properties", {})
                # title
                title = ""
                for k, v in pr.items():
                    if v.get("type") == "title":
                        title = "".join([x.get("plain_text", "") for x in v.get("title", [])])
                        break
                # skip if outline already present
                if outline_name:
                    exists = pr.get(outline_name)
                    if exists and exists.get("type") in ("rich_text", "title"):
                        if exists.get("rich_text") or exists.get("title"):
                            return {"page_id": pid, "status": "skipped"}
                # fetch markdown/paywall
                markdown = None
                pay = False
                try:
                    rsp = fc.scrape(url, formats=["markdown", "json"], smart_wait=True, screenshot=False)
                    status = rsp.get("statusCode") or 200
                    meta = extract_fields(rsp)
                    markdown = meta.get("markdown")
                    pay, _ = detect_paywall(markdown, None, int(status))
                except Exception:
                    pay = True
                    markdown = None
                # LLM generate
                out = _gen_outline(provider, title=title or url, url=url, source=None, publish_time=None, markdown=markdown, paywall=pay)
                # write property
                if outline_name:
                    try:
                        sink.cli.pages.update(page_id=pid, properties={outline_name: {"rich_text": [{"text": {"content": out.get("summary") or ""}}]}})
                    except Exception:
                        pass
                # write blocks
                blocks = []
                blocks.append({"object": "block", "type": "heading_2", "heading_2": {"rich_text": [{"type": "text", "text": {"content": "自动大纲（LLM）"}}]}})
                if out.get("summary"):
                    blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {"content": out.get("summary")}}]}})
                for b in out.get("bullets", [])[:6]:
                    blocks.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": str(b)}}]}})
                try:
                    sink.cli.blocks.children.append(pid, children=blocks)  # type: ignore
                except Exception:
                    pass
                return {"page_id": pid, "status": "ok"}
            except Exception as e:
                if attempt >= max_try:
                    return {"page_id": str(ref.get("id")), "status": "error", "error": str(e)[:120]}
                time.sleep(1.5 * attempt)

    bs = int(batch_size) if (batch_size is not None) else int(getattr(s, "outline_batch_size", 20) or 20)
    max_workers = max(1, min(len(pages), bs))
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = [ex.submit(_process_one, ref) for ref in pages]
        for f in as_completed(futs):
            r = f.result()
            rep.details.append(r)
            if r.get("status") == "ok":
                rep.success += 1
            elif r.get("status") == "skipped":
                rep.skipped += 1
            else:
                rep.failed += 1
    return rep
