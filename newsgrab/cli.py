from __future__ import annotations

import argparse
import json
import logging
import os
from datetime import datetime

from .pipeline import run_once, replay_urls
from .schedule import start as schedule_start, _load_sources_yaml, _domain_from_url, replay_429_for_domain
from .config import load_settings
from notion_client import Client
from newsgrab.notion_sink import NotionSink, URL_CAND
from newsgrab.enrich import enrich_latest, list_pages_needing_outline, enrich_outlines_for_pages
from newsgrab.hotspots import analyze_hotspots, ContentItemLite, hotspot_result_to_dict
from newsgrab.notion_hotspots_sink import HotspotNotionSink
from newsgrab.notion_source import fetch_recent_pages_from_notion, map_page_to_content_item
from newsgrab.translate import translate_title_to_zh
from newsgrab.report_models import ReportConfig
from newsgrab.report_planner import build_report_plan
from newsgrab.report_writer import generate_daily_report_markdown


def _setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )


def cmd_run(args: argparse.Namespace) -> int:
    _setup_logging()
    s = load_settings(args.config)
    kw = None
    if args.keywords:
        kw = [x.strip() for x in args.keywords.split(",") if x.strip()]
    src = None
    if args.sources:
        src = [x.strip() for x in args.sources.split(",") if x.strip()]
    stats = run_once(
        keywords=kw,
        sources=src,
        limit=args.limit,
        config_path=args.config,
        metadata_only=bool(getattr(args, "metadata_only", False)),
        zh_title=bool(getattr(args, "zh_title", False)),
        since_days=int(getattr(args, "since_days", 7)) if getattr(args, "since_days", None) is not None else 7,
        include_outline=False,  # outline moved to second-stage enrich job
        settings=s,
    )
    try:
        report = stats.model_dump()  # pydantic v2
    except Exception:
        report = stats.dict()
    logging.info("report: %s", json.dumps(report, ensure_ascii=False))
    # write to logs
    os.makedirs("newsgrab/logs", exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    with open(f"newsgrab/logs/run_report_{ts}.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    # Also print created list in a concise form for verification
    if report.get("created"):
        print("\nCreated pages:")
        for r in report["created"]:
            print(f"- {r.get('page_id')} | {r.get('title')} | {r.get('url')}")
    # optional: after-run enrich for created pages
    if bool(getattr(args, "outline", False)):
        created = report.get("created") or []
        if created:
            pages = [{"id": it.get("page_id"), "url": it.get("url")} for it in created if it.get("page_id")]
            er = enrich_outlines_for_pages(pages, settings=s)
            print(json.dumps({"outline_batch": {"total": er.total, "success": er.success, "failed": er.failed, "skipped": er.skipped}}, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="newsgrab", description="News grab and ingest to Notion")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run once")
    r.add_argument("--keywords", default=None, help="comma-separated keywords")
    r.add_argument("--sources", default=None, help="comma-separated domains, e.g. bloomberg.com,reuters.com")
    r.add_argument("--limit", type=int, default=30)
    r.add_argument("--config", default=None, help="config.yaml path")
    r.add_argument("--metadata-only", action="store_true", help="only store title+url(+publish time), skip scraping")
    r.add_argument("--zh-title", action="store_true", help="translate title to Chinese before writing")
    r.add_argument("--since-days", type=int, default=7, help="only include news within N days (default 7)")
    r.add_argument("--outline", action="store_true", help="append LLM outline and write summary to 大纲")
    r.set_defaults(func=cmd_run)

    # Schedule: APScheduler-based daily batches with 429 replay
    def cmd_schedule(args: argparse.Namespace) -> int:
        _setup_logging()
        s = load_settings(args.config)
        # CLI override for metadata_only: --full-scrape forces False; else fall back to --metadata-only or settings
        md = None
        if getattr(args, 'full_scrape', False):
            md = False
        elif getattr(args, 'metadata_only', False):
            md = True
        # since_days override
        sd = int(args.since_days) if getattr(args, 'since_days', None) is not None else getattr(s, 'schedule_since_days', 7)
        schedule_start(settings=s, metadata_only=md, since_days=sd)
        return 0

    sch = sub.add_parser("schedule", help="run daily batches via APScheduler (see sources.yaml)")
    sch.add_argument("--config", default=None, help="config.yaml path")
    g = sch.add_mutually_exclusive_group()
    g.add_argument("--metadata-only", action="store_true", help="only store metadata during scheduled runs (default or SCHEDULE_METADATA_ONLY)")
    g.add_argument("--full-scrape", action="store_true", help="override to enable scraping during scheduled runs")
    sch.add_argument("--since-days", type=int, default=None, help="time window for scheduled runs (default from SCHEDULE_SINCE_DAYS or 7)")
    sch.set_defaults(func=cmd_schedule)

    # Retry 429: reprocess URLs from latest or given report
    def cmd_retry_429(args: argparse.Namespace) -> int:
        _setup_logging()
        # read report
        path = args.report
        if not path:
            # pick latest from logs
            try:
                files = [x for x in os.listdir("newsgrab/logs") if x.startswith("run_report_") and x.endswith(".json")]
                files.sort()
                path = os.path.join("newsgrab/logs", files[-1]) if files else None
            except Exception:
                path = None
        if not path or not os.path.exists(path):
            print(json.dumps({"error": "report not found"}, ensure_ascii=False))
            return 2
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        urls_all = list(dict.fromkeys(data.get("retry_429", []) or []))
        if args.max and args.max > 0:
            urls_all = urls_all[: args.max]
        if not urls_all:
            print(json.dumps({"retry_urls": 0}, ensure_ascii=False))
            return 0
        # group by domain and replay per domain at reduced QPS
        s = load_settings(args.config)
        y = _load_sources_yaml()
        domain_qps = y.get("domain_qps") or {}
        factor = float(getattr(s, "retry_429_qps_factor", 0.5) or 0.5)
        # buckets
        buckets = {}
        for u in urls_all:
            d = _domain_from_url(u)
            buckets.setdefault(d, []).append(u)
        total_urls = 0
        for dom, urls in buckets.items():
            base_qps = float(domain_qps.get(dom, s.qps))
            replay_429_for_domain(dom, urls, base_qps=base_qps, domain_qps=domain_qps, qps_factor=factor, metadata_only=bool(getattr(args, "metadata_only", False)), zh_title=bool(getattr(args, "zh_title", False)), include_outline=bool(getattr(args, "outline", False)), settings=s)
            total_urls += len(urls)
        print(json.dumps({"replayed": total_urls}, ensure_ascii=False, indent=2))
        return 0

    rr = sub.add_parser("retry-429", help="replay URLs that hit 429 from a run_report JSON")
    rr.add_argument("--report", default=None, help="path to run_report_*.json (default picks latest)")
    rr.add_argument("--max", type=int, default=0, help="max URLs to retry (0=all)")
    rr.add_argument("--config", default=None)
    rr.add_argument("--metadata-only", action="store_true")
    rr.add_argument("--zh-title", action="store_true")
    rr.add_argument("--outline", action="store_true")
    rr.set_defaults(func=cmd_retry_429)

    # Enrich outlines as a standalone batch
    def cmd_enrich_outlines(args: argparse.Namespace) -> int:
        _setup_logging()
        s = load_settings(args.config)
        srcs = None
        if args.sources:
            srcs = [x.strip() for x in args.sources.split(",") if x.strip()]
        pages = list_pages_needing_outline(s.notion_database_id, limit=args.limit, since_days=args.since_days, source_filter=srcs, settings=s)
        rep = enrich_outlines_for_pages(pages, settings=s, batch_size=args.batch_size, retry_max=args.retry)
        print(json.dumps({"total": rep.total, "success": rep.success, "failed": rep.failed, "skipped": rep.skipped}, ensure_ascii=False, indent=2))
        return 0

    eo = sub.add_parser("enrich-outlines", help="batch-generate outlines for pages lacking outline")
    eo.add_argument("--limit", type=int, default=20)
    eo.add_argument("--since-days", type=int, default=None)
    eo.add_argument("--sources", default=None, help="comma-separated domains to filter")
    eo.add_argument("--batch-size", type=int, dest="batch_size", default=None, help="override OUTLINE_BATCH_SIZE for this run")
    eo.add_argument("--retry", type=int, dest="retry", default=None, help="override OUTLINE_RETRY_MAX for this run")
    eo.add_argument("--config", default=None)
    eo.set_defaults(func=cmd_enrich_outlines)

    # hotspots: analyze recent N-day topics from Notion
    def cmd_hotspots(args: argparse.Namespace) -> int:
        _setup_logging()
        s = load_settings(args.config)
        # fetch recent pages
        sources_filter = None
        if args.sources:
            sources_filter = [x.strip() for x in args.sources.split(",") if x.strip()]
        pages = fetch_recent_pages_from_notion(s, since_days=args.since_days, sources_filter=sources_filter, page_limit=max(50, args.limit * 20))
        sink = NotionSink(s.notion_token, s.notion_database_id, settings=s)
        items: list[ContentItemLite] = []
        for p in pages:
            try:
                it = map_page_to_content_item(p, sink, s)
                if not it:
                    continue
                if sources_filter and it.source_name not in set(sources_filter):
                    continue
                items.append(it)
            except Exception:
                continue
        # analyze
        result = analyze_hotspots(items, s, since_days=args.since_days, limit=args.limit, watchlist=args.watchlist, min_articles=args.min_articles)
        topics = result.topics
        # Optional: write leaderboard page to Notion hotspots DB
        if getattr(args, "write_notion", False):
            dbid = args.notion_db_id or getattr(s, "notion_hotspots_database_id", None)
            if not dbid:
                print("--write-notion requested but NOTION_HOTSPOTS_DATABASE_ID is not configured.")
            else:
                try:
                    writer = HotspotNotionSink(s.notion_token, dbid)
                    idmap = {it.id: it for it in items}
                    page_id = writer.create_leaderboard_page(result, items_by_id=idmap, watchlist=args.watchlist)
                    if page_id:
                        print(f"Notion leaderboard page created: {page_id}")
                    else:
                        print("Failed to create Notion leaderboard page.")
                except Exception as e:
                    print(f"Failed to write hotspots to Notion: {e}")
        # JSON output branch
        if args.as_json:
            try:
                import json
                idmap = {it.id: it for it in items}
                payload = hotspot_result_to_dict(result, items_by_id=idmap, max_samples_per_topic=3)
                js = json.dumps(payload, ensure_ascii=False, indent=2)
                if args.output:
                    with open(args.output, 'w', encoding='utf-8') as f:
                        f.write(js)
                    print(f"Saved JSON to: {args.output}")
                else:
                    print(js)
            except Exception as e:
                print(f"Failed to output JSON: {e}")
            return 0
        # pretty print
        print(f"Hotspots (last {result.window_days} days, generated_at={result.generated_at.strftime('%Y-%m-%dT%H:%M:%SZ')})")
        print("-" * 55)
        if not topics:
            print("No hot topics.")
            return 0
        idmap = {it.id: it for it in items}
        for idx, t in enumerate(topics[: args.limit], 1):
            print(f"{idx}) {t.display_name} ({t.topic_key})")
            print(f"   Score: {t.score:.3f}  Articles: {t.article_count}  Sources: {t.source_count}")
            if t.earliest_time or t.latest_time:
                et = t.earliest_time.strftime('%Y-%m-%d') if t.earliest_time else '-'
                lt = t.latest_time.strftime('%Y-%m-%d') if t.latest_time else '-'
                print(f"   Time:  earliest={et}  latest={lt}")
            # sample items
            samples = []
            for i in t.item_ids:
                it = idmap.get(i)
                if it:
                    samples.append(f"- [{it.source_name}] {it.title}")
                if len(samples) >= 3:
                    break
            if samples:
                print("   Sample items:")
                for sline in samples:
                    print("     ", sline)
            print()
        return 0

    hs = sub.add_parser("hotspots", help="analyze hotspots from recent Notion pages")
    hs.add_argument("--since-days", type=int, default=7)
    hs.add_argument("--limit", type=int, default=5)
    hs.add_argument("--min-articles", type=int, default=2)
    hs.add_argument("--watchlist", default=None)
    hs.add_argument("--sources", default=None, help="comma-separated source_name filters (e.g. reuters.com,www.ft.com)")
    hs.add_argument("--config", default=None)
    hs.add_argument("--json", "--as-json", dest="as_json", action="store_true", help="output JSON instead of text")
    hs.add_argument("--output", default=None, help="when --json is set, write JSON to file path instead of stdout")
    hs.add_argument("--write-notion", action="store_true", help="also write a leaderboard page to Notion (requires NOTION_HOTSPOTS_DATABASE_ID)")
    hs.add_argument("--notion-db-id", default=None, help="override hotspots database id for this run")
    hs.set_defaults(func=cmd_hotspots)

    # daily-report: generate Markdown daily report from Notion -> hotspots -> planner -> writer
    def cmd_daily_report(args: argparse.Namespace) -> int:
        _setup_logging()
        s = load_settings(args.config)
        # Step 1: ReportConfig
        try:
            prof = args.profile_name or "TechDaily_CN"
            tz = "Asia/Shanghai"
            watchlists = [args.watchlist] if getattr(args, "watchlist", None) else []
            sources_list = None
            if args.sources:
                sources_list = [x.strip() for x in args.sources.split(",") if x.strip()]
            cfg = ReportConfig(
                profile_name=prof,
                window_days=int(args.since_days),
                timezone=tz,
                watchlists=watchlists,
                sources=sources_list,
                top_k_topics=int(args.limit_topics),
                min_articles_per_topic=int(args.min_articles),
                max_articles_per_topic=int(args.max_articles),
                style=str(args.style or "newsletter_cn"),
                include_appendix=True,
                output_format="markdown",
            )
        except Exception as e:
            print(f"配置构建失败：{e}")
            return 2

        # Step 2: fetch from Notion and map to ContentItemLite
        try:
            pages = fetch_recent_pages_from_notion(s, since_days=cfg.window_days, sources_filter=sources_list, page_limit=max(50, cfg.top_k_topics * 30))
        except Exception as e:
            print(f"从 Notion 获取页面失败：{e}")
            return 2
        sink = NotionSink(s.notion_token, s.notion_database_id, settings=s)
        items: list[ContentItemLite] = []
        for p in pages:
            try:
                it = map_page_to_content_item(p, sink, s)
                if not it:
                    continue
                if sources_list and it.source_name not in set(sources_list):
                    continue
                items.append(it)
            except Exception:
                continue
        if not items:
            print("最近时间窗口内没有可用文章，未生成日报。")
            return 0

        # Step 3: hotspots
        try:
            watch = watchlists[0] if watchlists else None
            result = analyze_hotspots(items, s, since_days=cfg.window_days, limit=cfg.top_k_topics, watchlist=watch, min_articles=cfg.min_articles_per_topic)
        except Exception as e:
            print(f"热点分析失败：{e}")
            return 2
        if not (getattr(result, "topics", None) or []):
            print("热点分析结果为空，本次不生成日报。")
            return 0
        items_by_id = {it.id: it for it in items}

        # Step 4: planner
        try:
            plan = build_report_plan(cfg, result, items_by_id)
        except Exception as e:
            print(f"构建日报规划失败：{e}")
            return 2
        if not plan.topics or plan.total_topics == 0:
            print("日报规划为空，本次不生成日报。")
            return 0

        # Step 5: writer
        try:
            draft = generate_daily_report_markdown(plan, cfg, s)
        except Exception as e:
            print(f"生成日报正文失败：{e}")
            return 2

        # Step 6: output
        logging.info(
            "daily-report: topics=%d, articles=%d, window_days=%d",
            plan.total_topics,
            plan.total_articles,
            plan.window_days,
        )
        if getattr(args, "output", None):
            path = args.output
            try:
                d = os.path.dirname(path)
                if d:
                    os.makedirs(d, exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(draft.markdown)
                print(f"Daily report saved to: {path}")
            except Exception as e:
                print(f"写入文件失败：{e}")
                return 2
            return 0
        else:
            print(draft.markdown)
            return 0

    dr = sub.add_parser("daily-report", help="generate a Markdown daily report from Notion recent pages")
    dr.add_argument("--since-days", type=int, default=1, help="time window in days for the report (default 1)")
    dr.add_argument("--limit-topics", type=int, default=3, help="max number of topics to include")
    dr.add_argument("--min-articles", type=int, default=2, help="min articles per topic to consider")
    dr.add_argument("--max-articles", type=int, default=3, help="max representative articles per topic")
    dr.add_argument("--watchlist", default=None, help="topic watchlist key to restrict analysis")
    dr.add_argument("--sources", default=None, help="comma-separated sources filter (e.g., reuters.com,www.ft.com)")
    dr.add_argument("--style", default="newsletter_cn")
    dr.add_argument("--profile-name", default=None)
    dr.add_argument("--output", default=None, help="output file path for the Markdown (stdout if omitted)")
    dr.add_argument("--config", default=None)
    dr.set_defaults(func=cmd_daily_report)

    # cleanup: list (and optionally archive) pages with empty URL column
    def cmd_cleanup(args: argparse.Namespace) -> int:
        _setup_logging()
        s = load_settings(args.config)
        sink = NotionSink(s.notion_token, s.notion_database_id)
        # accept url or rich_text column for URL storage
        url_prop, meta = sink._find_prop(URL_CAND)
        if not url_prop:
            url_prop, meta = sink._find_prop(URL_CAND, expected_type="url")
        if not url_prop:
            url_prop, meta = sink._find_prop(URL_CAND, expected_type="rich_text")
        if not url_prop:
            print(json.dumps({"error": "URL property not found"}, ensure_ascii=False))
            return 2
        cli = Client(auth=s.notion_token)
        collected = []
        start = None
        while True:
            payload = {"database_id": s.notion_database_id, "filter": {"property": url_prop, "url": {"is_empty": True}}, "page_size": 100}
            if start:
                payload["start_cursor"] = start
            resp = cli.databases.query(**payload)
            results = resp.get("results", [])
            collected.extend([r.get("id") for r in results])
            if not resp.get("has_more"):
                break
            start = resp.get("next_cursor")
        print(json.dumps({"empty_url_count": len(collected)}, ensure_ascii=False, indent=2))
        if args.delete and collected:
            for pid in collected:
                cli.pages.update(page_id=pid, archived=True)
            print(json.dumps({"archived": len(collected)}, ensure_ascii=False, indent=2))
        return 0

    c = sub.add_parser("cleanup-empty", help="list/cleanup pages with empty URL column")
    c.add_argument("--delete", action="store_true", help="archive pages with empty URL")
    c.add_argument("--config", default=None)
    c.set_defaults(func=cmd_cleanup)

    # inspect DB properties and sample rows
    def cmd_inspect(args: argparse.Namespace) -> int:
        _setup_logging()
        s = load_settings(args.config)
        cli = Client(auth=s.notion_token)
        db = cli.databases.retrieve(s.notion_database_id)
        props = db.get("properties", {})
        print(json.dumps({k: v.get("type") for k, v in props.items()}, ensure_ascii=False, indent=2))
        # list last 5 pages
        try:
            data = cli.databases.query(**{"database_id": s.notion_database_id, "page_size": 5, "sorts": [{"timestamp": "last_edited_time", "direction": "descending"}]})
        except Exception as e:
            print(json.dumps({"error": str(e)}, ensure_ascii=False))
            return 0
        rows = []
        for it in data.get("results", []):
            row = {"id": it.get("id")}
            for name, meta in it.get("properties", {}).items():
                t = meta.get("type")
                if t == "title":
                    row["title"] = "".join([x.get("plain_text", "") for x in meta.get("title", [])])
                elif t == "url":
                    row["url"] = meta.get("url")
                elif t == "rich_text" and ("url" in name.lower() or "网址" in name.lower()):
                    row["url_rich"] = "".join([x.get("plain_text", "") for x in meta.get("rich_text", [])])
                elif t == "date" and ("publish" in name.lower() or "发布时间" in name.lower()):
                    row["publish"] = (meta.get("date") or {}).get("start")
            rows.append(row)
        print(json.dumps({"rows": rows}, ensure_ascii=False, indent=2))
        return 0

    i = sub.add_parser("inspect-db", help="print DB property types and last rows")
    i.add_argument("--config", default=None)
    i.set_defaults(func=cmd_inspect)

    # repair: for latest N pages, if URL property is empty but bookmark exists, fill URL; if title is default, set title from URL
    def cmd_repair(args: argparse.Namespace) -> int:
        _setup_logging()
        s = load_settings(args.config)
        from weflow.platforms.notion.client import NotionClient as WFNotion
        cli_raw = Client(auth=s.notion_token, notion_version="2022-06-28")
        sink = NotionSink(s.notion_token, s.notion_database_id)
        wf = WFNotion(s.notion_token)
        # find url prop and title prop
        url_prop, url_meta = sink._find_prop(URL_CAND)
        title_prop, _ = sink._find_prop(["文档名称", "Title", "名称", "Name", "新闻标题"], expected_type="title")
        if not title_prop:
            print(json.dumps({"error": "title property not found"}, ensure_ascii=False))
            return 2
        # list latest N pages
        data = wf.query_database(s.notion_database_id, page_size=args.count, sorts=[{"timestamp": "last_edited_time", "direction": "descending"}])
        fixed = 0
        for it in data.get("results", []):
            pid = it.get("id")
            props = it.get("properties", {})
            # current title & url
            t = ''.join([x.get('plain_text','') for x in props.get(title_prop,{}).get('title',[])])
            cur_url = None
            if url_prop:
                if (props.get(url_prop,{}).get('type')=='url'):
                    cur_url = props.get(url_prop,{}).get('url')
                elif props.get(url_prop,{}).get('type')=='rich_text':
                    cur_url = ''.join([x.get('plain_text','') for x in props.get(url_prop,{}).get('rich_text',[])])
            if cur_url:
                continue
            # fetch children to find bookmark url
            blocks = cli_raw.blocks.children.list(block_id=pid, page_size=50)
            url_candidate = None
            for b in blocks.get('results', []):
                if b.get('type')=='bookmark':
                    url_candidate = (b.get('bookmark') or {}).get('url')
                    if url_candidate:
                        break
            if not url_candidate:
                continue
            # prepare update
            update_props = {}
            if url_prop:
                if url_meta.get('type')=='url':
                    update_props[url_prop] = {"url": url_candidate}
                else:
                    update_props[url_prop] = {"rich_text": [{"text": {"content": url_candidate}}]}
            # set title if looks default
            if not t or t.strip() in ("新文档", "Untitled"):
                # derive a simple title from URL
                from urllib.parse import urlparse
                path = urlparse(url_candidate).path.rstrip('/')
                seg = path.split('/')[-1] or url_candidate
                seg = seg[:80]
                update_props[title_prop] = {"title": [{"text": {"content": seg}}]}
            if update_props:
                cli_raw.pages.update(page_id=pid, properties=update_props)
                fixed += 1
        print(json.dumps({"repaired": fixed}, ensure_ascii=False, indent=2))
        return 0

    rp = sub.add_parser("repair-latest", help="fill URL/title from bookmark for latest pages")
    rp.add_argument("--count", type=int, default=20)
    rp.add_argument("--config", default=None)
    rp.set_defaults(func=cmd_repair)

    # enrich latest pages with LLM outline
    def cmd_enrich(args: argparse.Namespace) -> int:
        _setup_logging()
        items = enrich_latest(count=args.count)
        print(json.dumps({"updated": items}, ensure_ascii=False, indent=2))
        return 0

    en = sub.add_parser("enrich", help="LLM outline for latest pages")
    en.add_argument("--count", type=int, default=10)
    en.set_defaults(func=cmd_enrich)

    # translate titles to Chinese for latest N pages
    def cmd_translate_latest(args: argparse.Namespace) -> int:
        _setup_logging()
        s = load_settings(args.config)
        from weflow.platforms.notion.client import NotionClient as WFNotion
        wf = WFNotion(s.notion_token)
        sink = NotionSink(s.notion_token, s.notion_database_id)
        title_prop, _ = sink._find_prop(["新闻标题", "文档名称", "Title", "名称", "Name"], expected_type="title")
        if not title_prop:
            print(json.dumps({"error": "title property not found"}, ensure_ascii=False))
            return 2
        data = wf.query_database(s.notion_database_id, page_size=args.count, sorts=[{"timestamp":"last_edited_time","direction":"descending"}])
        changed = 0
        for it in data.get("results", []):
            pid = it.get("id")
            pr = it.get("properties", {})
            t = "".join([x.get("plain_text", "") for x in pr.get(title_prop, {}).get("title", [])])
            if t and any('\u4e00' <= ch <= '\u9fff' for ch in t):
                continue
            zh = translate_title_to_zh(t or "")
            if zh and zh != t:
                Client(auth=s.notion_token, notion_version="2022-06-28").pages.update(page_id=pid, properties={title_prop: {"title": [{"text": {"content": zh}}]}})
                changed += 1
        print(json.dumps({"translated": changed}, ensure_ascii=False, indent=2))
        return 0

    tl = sub.add_parser("translate-latest", help="translate latest N titles to Chinese")
    tl.add_argument("--count", type=int, default=50)
    tl.add_argument("--config", default=None)
    tl.set_defaults(func=cmd_translate_latest)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
