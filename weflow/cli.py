from __future__ import annotations

"""
命令行入口：
- 提供 `generate` 子命令，一键执行：生成 → 渲染 → 微信草稿/Notion 同步。
- 通过环境变量配置 LLM、微信、Notion 凭据。
"""

import argparse
import os
import json
import logging
import sys

from weflow.config import get_settings
from weflow.llm.openai_provider import OpenAIChatProvider
from weflow.llm.mock_provider import MockLLMProvider
from weflow.generator.orchestrator import ArticleGenerator
from weflow.llm.provider import LLMRequest
from weflow.generator import prompts
from weflow.platforms.wechat.client import WeChatClient
from weflow.platforms.notion.client import NotionClient
from weflow.sync.service import run_pipeline, GenerateOptions
from weflow.connectors.rss import RSSFetcher
from weflow.sources import DEFAULT_RSS_SOURCES
from weflow.connectors.newsapi import NewsAPIFetcher
from weflow.sources_config import load_sources_yaml
from weflow.extract import extract_from_url
from weflow.dedup import build_clusters
from weflow.classify import classify_category, looks_like_entertainment
from weflow.rank import ClusterInfo, score_cluster
from weflow.rank import set_authority_weights
from weflow.planner import Plan, create_notion_plan_page
from weflow.utils import humanize_title
from weflow.utils.text import maybe_unescape_unicode_escapes
from weflow.compliance.checks import run_basic_checks
from weflow.render.wechat_html import render_wechat_article
from weflow.platforms.wechat.client import WeChatClient
from weflow.utils.wechat_limits import enforce_wechat_title_digest, safe_truncate_bytes
from weflow.render.html_images import replace_images_with_wechat_urls


def _setup_logging(level: str) -> None:
    """初始化日志格式与级别。"""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )


def cmd_generate(args: argparse.Namespace) -> int:
    """处理 generate 子命令：根据输入参数跑通全流程并打印结果。"""
    settings = get_settings()
    _setup_logging(settings.app.log_level)

    # LLM provider
    if settings.llm.provider == "openai":
        if not settings.llm.openai_api_key:
            print("OPENAI_API_KEY not set", file=sys.stderr)
            return 2
        provider = OpenAIChatProvider(api_key=settings.llm.openai_api_key, model=settings.llm.openai_model)
    elif settings.llm.provider == "deepseek":
        # DeepSeek 采用 OpenAI 兼容协议：
        # - OPENAI_BASE_URL=https://api.deepseek.com/v1
        # - OPENAI_MODEL=deepseek-chat（或 deepseek-reasoner 等）
        if not settings.llm.openai_api_key:
            print("OPENAI_API_KEY (DeepSeek API Key) not set", file=sys.stderr)
            return 2
        # 如果未设置 Base URL，自动设定为 DeepSeek
        import os as _os
        if not settings.llm.openai_base_url:
            _os.environ.setdefault("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
        provider = OpenAIChatProvider(api_key=settings.llm.openai_api_key, model=settings.llm.openai_model)
    elif settings.llm.provider == "mock":
        provider = MockLLMProvider()
    else:
        print(f"Unsupported LLM provider: {settings.llm.provider}", file=sys.stderr)
        return 2

    # 允许通过文件方式提供 SOP（便于多行提示词）
    sop_text = None
    if getattr(args, "sop_file", None):
        try:
            with open(args.sop_file, "r", encoding="utf-8") as f:
                sop_text = f.read()
        except Exception as e:
            print(f"读取 SOP 文件失败: {e}", file=sys.stderr)
            return 2
    elif getattr(args, "sop", None):
        sop_text = args.sop

    generator = ArticleGenerator(provider=provider)

    wechat = None
    if args.wechat:
        if not settings.wechat.appid or not settings.wechat.appsecret:
            print("WECHAT_APPID/WECHAT_APPSECRET not set; skipping WeChat sync", file=sys.stderr)
        else:
            wechat = WeChatClient(settings.wechat)

    notion = None
    if args.notion:
        if not settings.notion.token or not settings.notion.database_id:
            print("NOTION_TOKEN/NOTION_DATABASE_ID not set; skipping Notion sync", file=sys.stderr)
        else:
            notion = NotionClient(settings.notion.token)

    # 解析参考网址列表
    sources = None
    if getattr(args, "sources", None):
        sources = [s.strip() for s in args.sources.split(",") if s.strip()]

    # 期望长度（字数）：默认3000，可通过 --length 调整（如 800/1200/1500）
    try:
        length_hint = int(getattr(args, "length", 3000))
    except Exception:
        length_hint = 3000

    opts = GenerateOptions(
        topic=args.topic,
        industry=args.industry,
        author=args.author or "",
        sop_prompt=sop_text,
        title_override=args.title,
        cover_image_path=args.cover,
        upload_images=[],
        sync_wechat=bool(args.wechat),
        sync_notion=bool(args.notion),
        sources=sources,
        fast=bool(getattr(args, "fast", False)),
        with_social=not bool(getattr(args, "no_social", False)),
        length_hint=length_hint,
    )

    result = run_pipeline(settings, generator, wechat, notion, options=opts)
    if getattr(args, "quiet", False):
        # 仅输出关键信息，避免长输出导致超时
        out = {
            "title": result.get("title"),
            "category": result.get("category"),
            "notion": {
                k: result.get("notion", {}).get(k)
                for k in ("id", "url")
                if k in result.get("notion", {})
            },
            "wechat": {
                k: result.get("wechat", {}).get(k)
                for k in ("media_id", "item")
                if k in result.get("wechat", {})
            },
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    """解析命令行参数并分发子命令。"""
    parser = argparse.ArgumentParser(prog="weflow", description="生成→微信草稿→Notion 同步的一体化流水线")
    sub = parser.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="生成文章并同步到微信草稿与 Notion")
    g.add_argument("--topic", required=True, help="生成主题（文章要写的主题）")
    g.add_argument("--industry", required=True, help="行业：tech/finance/semiconductor（可用中文）")
    g.add_argument("--author", default="", help="微信草稿的作者名（可选）")
    g.add_argument("--title", default=None, help="自定义标题（可选）")
    g.add_argument("--sop", default=None, help="覆盖默认的 SOP 系统提示词（可选，直接写入一段文本）")
    g.add_argument("--sop-file", default=None, help="从文件读取 SOP 系统提示词（可选，优先于 --sop）")
    g.add_argument("--cover", default=None, help="封面图路径（将作为永久素材上传，可选）")
    g.add_argument("--wechat", action="store_true", help="是否同步到微信草稿")
    g.add_argument("--notion", action="store_true", help="是否同步到 Notion 数据库")
    g.add_argument("--sources", default=None, help="可选：参考网址，逗号分隔")
    g.add_argument("--fast", action="store_true", help="快速模式：仅生成简短正文，便于连通性测试")
    g.add_argument("--no-social", action="store_true", help="跳过小红书/微博改写，减少调用耗时")
    g.add_argument("--length", default=3000, help="期望字数（仅作为提示词传递，如 800/1200/1500）")
    g.add_argument("--quiet", action="store_true", help="仅输出关键信息（Notion/微信的ID与URL）")
    g.set_defaults(func=cmd_generate)

    # 阶段A：采集与抽取预览（不落库，打印JSON示例）
    def cmd_fetch_preview(args: argparse.Namespace) -> int:
        settings = get_settings()
        _setup_logging(settings.app.log_level)
        all_items = []
        for src in DEFAULT_RSS_SOURCES:
            fetcher = RSSFetcher(name=src["name"], url=src["url"])  # RSS 抓取器实例
            try:
                items = fetcher.fetch(limit=args.limit, hours=args.hours)
                all_items.extend(items)
            except Exception as e:
                logging.warning("源 %s 抓取失败: %s", src["name"], e)
        # 抽取前N条做正文抽取预览
        preview = []
        for it in all_items[: min(5, len(all_items))]:
            try:
                ext = extract_from_url(it.url)
                preview.append({
                    "source": it.source,
                    "url": it.url,
                    "title": humanize_title(ext.title or it.title, it.url),
                    "excerpt": (ext.text or "").strip()[:160],
                    "images": ext.images[:3],
                })
            except Exception as e:
                preview.append({"source": it.source, "url": it.url, "error": str(e)})
        out = {
            "count": len(all_items),
            "preview": preview,
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    fp = sub.add_parser("fetch-and-preview", help="抓取RSS并抽取正文做预览（阶段A）")
    fp.add_argument("--hours", type=int, default=24, help="只保留近N小时内的内容")
    fp.add_argument("--limit", type=int, default=50, help="每源最大抓取条数")
    fp.set_defaults(func=cmd_fetch_preview)

    # 阶段B：聚类与分类预览
    def cmd_fetch_cluster(args: argparse.Namespace) -> int:
        settings = get_settings()
        _setup_logging(settings.app.log_level)
        # 1) 抓取
        raw = []
        for src in DEFAULT_RSS_SOURCES:
            fetcher = RSSFetcher(name=src["name"], url=src["url"])  # RSS 抓取器实例
            try:
                items = fetcher.fetch(limit=args.limit, hours=args.hours)
                raw.extend(items)
            except Exception as e:
                logging.warning("源 %s 抓取失败: %s", src["name"], e)
        # 2) 抽取正文
        extracted = []
        for it in raw:
            try:
                art = extract_from_url(it.url)
                text = art.text or ""
                title = humanize_title(art.title or it.title, it.url)
            except Exception as e:
                logging.warning("抽取失败 %s: %s; 回退到RSS摘要", it.url, e)
                text = (it.summary or "")
                title = humanize_title(it.title, it.url)
            # 过滤娱乐向内容（在进行回退后再判断）
            try:
                if looks_like_entertainment(title, text):
                    continue
            except Exception:
                pass
            extracted.append((it.source, it.url, title, text))
        # 若全部被过滤或抽取失败，则退回到RSS标题/摘要，确保有输出便于预览
        if not extracted:
            for it in raw:
                text = (it.summary or it.title or "")
                title = humanize_title(it.title, it.url)
                extracted.append((it.source, it.url, title, text))

        # 3) 聚类
        clusters = build_clusters(extracted, threshold=args.threshold)
        # 4) 代表文分类与预览
        preview = []
        for c in clusters[: args.preview]:
            rep = c.representative()
            cat = classify_category(rep.title, rep.text)
            preview.append({
                "cluster_id": c.cluster_id,
                "category": cat,
                "count": len(c.items),
                "title": rep.title[:80],
                "url": rep.url,
                "sources": list({x.source for x in c.items})[:5],
            })
        out = {"clusters": len(clusters), "preview": preview}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    fc = sub.add_parser("fetch-cluster", help="抓取→抽取→去重聚类→分类预览（阶段B）")
    fc.add_argument("--hours", type=int, default=24, help="只保留近N小时内的内容")
    fc.add_argument("--limit", type=int, default=50, help="每源最大抓取条数")
    fc.add_argument("--threshold", type=int, default=8, help="聚类海明距离阈值(越小越严格)")
    fc.add_argument("--preview", type=int, default=8, help="预览前N个簇")
    fc.set_defaults(func=cmd_fetch_cluster)

    # 阶段C：评分与立项到 Notion
    def cmd_rank_plan(args: argparse.Namespace) -> int:
        settings = get_settings()
        _setup_logging(settings.app.log_level)

        if not settings.notion.token or not settings.notion.database_id:
            print("NOTION_TOKEN/NOTION_DATABASE_ID 未配置；仅做本地预览", file=sys.stderr)
            notion = None
        else:
            notion = NotionClient(settings.notion.token)

        # 1) 抓取
        raw = []
        url_time: dict[str, str] = {}
        for src in DEFAULT_RSS_SOURCES:
            fetcher = RSSFetcher(name=src["name"], url=src["url"])  # RSS 抓取器实例
            try:
                items = fetcher.fetch(limit=args.limit, hours=args.hours)
                for it in items:
                    raw.append(it)
                    if it.published_at:
                        url_time[it.url] = it.published_at
            except Exception as e:
                logging.warning("源 %s 抓取失败: %s", src["name"], e)

        # 2) 抽取正文（失败回退摘要）
        extracted = []
        for it in raw:
            try:
                art = extract_from_url(it.url)
                text = art.text or (it.summary or "")
                title = humanize_title(art.title or it.title, it.url)
            except Exception as e:
                logging.warning("抽取失败 %s: %s; 回退摘要", it.url, e)
                text = (it.summary or "")
                title = humanize_title(it.title, it.url)
            if looks_like_entertainment(title, text):
                continue
            extracted.append((it.source, it.url, title, text))

        if not extracted:
            # 退回到RSS标题/摘要（不做娱乐过滤），确保流程可跑通
            for it in raw:
                text = (it.summary or it.title or "")
                title = it.title or it.url
                extracted.append((it.source, it.url, title, text))

        # 3) 聚类
        clusters = build_clusters(extracted, threshold=args.threshold)

        # 4) 构造评分输入
        infos: list[tuple[ClusterInfo, float, float]] = []  # (info, hot, risk)
        # 估计最大簇大小与最大时长
        max_size = max((len(c.items) for c in clusters), default=1)
        # 估计 recency_hours：按代表文URL找 published_at
        import datetime as dt
        from dateutil import parser as dateparser
        max_hours = args.max_hours
        for c in clusters:
            rep = c.representative()
            # recency
            hours = max_hours
            tstr = url_time.get(rep.url)
            if tstr:
                try:
                    t = dateparser.parse(tstr)
                    hours = max(0.0, (dt.datetime.utcnow().replace(tzinfo=dt.timezone.utc) - t).total_seconds() / 3600.0)
                except Exception:
                    hours = max_hours
            cat = classify_category(rep.title, rep.text)
            info = ClusterInfo(
                cluster_id=c.cluster_id,
                title=rep.title,
                url=rep.url,
                sources=[x.source for x in c.items],
                category=cat,
                recency_hours=hours,
                size=len(c.items),
                text=rep.text,
            )
            sr = score_cluster(info, max_size=max_size, max_hours=max_hours)
            infos.append((info, sr.hot, sr.risk))

        # 构建簇->URL列表映射（用于在 Notion 页面附上来源链接）
        cluster_urls = {c.cluster_id: [it.url for it in c.items] for c in clusters}

        # 5) 排序与TopK
        infos.sort(key=lambda x: x[1], reverse=True)
        topk = infos[: args.topk]

        # 6) 输出或写入 Notion
        plans = []
        for idx, (info, hot, risk) in enumerate(topk):
            tags: list[str] = []
            if idx == 0:
                tags.append("置顶")
            if idx < 5:
                tags.append("紧急")
            plan = Plan(
                cluster_id=info.cluster_id,
                title=humanize_title(info.title, info.url),
                url=info.url,
                category=info.category,
                hot=hot,
                risk=risk,
                sources=[u for u in cluster_urls.get(info.cluster_id, [info.url]) if isinstance(u, str) and u.startswith("http")][:10],
                tags=tags,
            )
            plans.append(plan)

        if args.dry_run or not notion:
            out = [{
                "cluster_id": p.cluster_id,
                "title": p.title[:80],
                "category": p.category,
                "hot": round(p.hot, 1),
                "tags": p.tags,
                "url": p.url,
            } for p in plans]
            print(json.dumps({"topk": len(plans), "items": out}, ensure_ascii=False, indent=2))
            return 0

        # 写入 Notion
        created = []
        for p in plans:
            try:
                resp = create_notion_plan_page(notion, settings.notion.database_id, p)
                created.append({"id": resp.get("id"), "url": resp.get("url"), "title": p.title[:80]})
            except Exception as e:
                logging.error("Notion 立项失败 %s: %s", p.title, e)

        print(json.dumps({"created": created}, ensure_ascii=False, indent=2))
        return 0

    rp = sub.add_parser("rank-and-plan", help="抓取→聚类→评分→立项写入 Notion（阶段C）")
    rp.add_argument("--hours", type=int, default=24, help="只保留近N小时内的内容")
    rp.add_argument("--limit", type=int, default=60, help="每源最大抓取条数")
    rp.add_argument("--threshold", type=int, default=8, help="聚类海明距离阈值(越小越严格)")
    rp.add_argument("--topk", type=int, default=50, help="立项数（默认TOP50）")
    rp.add_argument("--max-hours", type=int, default=48, help="时效上限，用于recency归一化")
    rp.add_argument("--dry-run", action="store_true", help="仅预览，不写入 Notion")
    rp.set_defaults(func=cmd_rank_plan)

    # 阶段D：从 Notion 立项生成并同步（Notion正文 + 微信草稿）
    def cmd_generate_from_notion(args: argparse.Namespace) -> int:
        settings = get_settings()
        _setup_logging(settings.app.log_level)

        if not settings.notion.token or not settings.notion.database_id:
            print("NOTION_TOKEN/NOTION_DATABASE_ID 未配置", file=sys.stderr)
            return 2
        notion = NotionClient(settings.notion.token)

        wechat = None
        if args.wechat:
            if not settings.wechat.appid or not settings.wechat.appsecret:
                print("WECHAT_APPID/WECHAT_APPSECRET 未配置；跳过微信草稿", file=sys.stderr)
            else:
                wechat = WeChatClient(settings.wechat)

        # 读取数据库schema，识别字段
        db = notion.get_database(settings.notion.database_id)
        props = db.get("properties", {})
        title_prop = next((k for k, v in props.items() if v.get("type") == "title"), "文档名称")
        cat_prop = next((k for k in ("类别", "Industry", "分类") if k in props), None)
        status_prop = next((k for k in ("状态", "Status") if k in props), None)
        hot_prop = next((k for k in ("热度分", "HotScore") if k in props), None)

        # 构造查询：状态=已立项（若存在），按热度分降序/更新时间降序
        query_filter = None
        if status_prop and props.get(status_prop, {}).get("type") == "status":
            try:
                options = [o.get("name") for o in props[status_prop]["status"]["options"]]
                if "已立项" in options:
                    query_filter = {"property": status_prop, "status": {"equals": "已立项"}}
            except Exception:
                pass
        sorts = []
        if hot_prop and props.get(hot_prop, {}).get("type") == "number":
            sorts.append({"property": hot_prop, "direction": "descending"})
        sorts.append({"timestamp": "last_edited_time", "direction": "descending"})

        data = notion.query_database(settings.notion.database_id, filter=query_filter, sorts=sorts, page_size=args.topk)
        results = data.get("results", [])
        if not results:
            print("未找到‘已立项’的页面或数据库为空", file=sys.stderr)
            return 1

        # LLM provider
        if settings.llm.provider == "openai":
            if not settings.llm.openai_api_key:
                print("OPENAI_API_KEY not set", file=sys.stderr)
                return 2
            provider = OpenAIChatProvider(api_key=settings.llm.openai_api_key, model=settings.llm.openai_model)
        elif settings.llm.provider == "deepseek":
            import os as _os
            if not settings.llm.openai_api_key:
                print("OPENAI_API_KEY (DeepSeek API Key) not set", file=sys.stderr)
                return 2
            if not settings.llm.openai_base_url:
                _os.environ.setdefault("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
            provider = OpenAIChatProvider(api_key=settings.llm.openai_api_key, model=settings.llm.openai_model)
        else:
            provider = MockLLMProvider()

        generator = ArticleGenerator(provider=provider)

        # 期望长度与是否生成社交文案
        try:
            length_hint = int(getattr(args, "length", 1200))
        except Exception:
            length_hint = 1200
        with_social = not bool(getattr(args, "no_social", False))

        created = []
        for page in results:
            page_id = page.get("id")
            properties = page.get("properties", {})
            # 取标题文本
            title_frag = properties.get(title_prop, {}).get("title", [])
            topic = "".join([t.get("plain_text", "") for t in title_frag]) or "选题"
            # 类别
            industry = "科技"
            try:
                if cat_prop:
                    meta = properties.get(cat_prop, {})
                    t = meta.get("type")
                    if t == "select":
                        industry = meta.get("select", {}).get("name") or industry
                    elif t == "multi_select":
                        arr = meta.get("multi_select", [])
                        if arr:
                            industry = arr[0].get("name") or industry
            except Exception:
                pass

            # 生成草稿（SOP 可来自文件或 --sop 入参；此处复用 generate 的解析逻辑较多，直接传入 args.sop/args.sop_file 更复杂，这里简单读取）
            sop_text = None
            if getattr(args, "sop_file", None):
                try:
                    with open(args.sop_file, "r", encoding="utf-8") as f:
                        sop_text = f.read()
                except Exception:
                    pass
            elif getattr(args, "sop", None):
                sop_text = args.sop

            # 读取来源（来源/Sources 属性，富文本以换行分隔）
            src_prop = None
            for k in ("来源", "Sources"):
                if k in properties:
                    src_prop = k
                    break
            source_urls = []
            if src_prop:
                try:
                    rt = properties.get(src_prop, {})
                    texts = []
                    if rt.get("type") in ("rich_text", "title"):
                        for frag in rt.get(rt.get("type"), []):
                            texts.append(frag.get("plain_text", ""))
                    joined = "\n".join(texts)
                    for line in joined.splitlines():
                        s = line.strip()
                        if s.startswith("http://") or s.startswith("https://"):
                            source_urls.append(s)
                except Exception:
                    pass
            draft = generator.generate(topic, industry, sop_prompt=sop_text, sources=source_urls or None, fast=False, with_social=with_social, length_hint=length_hint)
            # 若传入 --json-file，则覆盖正文为该 JSON 文本
            if getattr(args, "json_file", None):
                try:
                    with open(args.json_file, "r", encoding="utf-8") as jf:
                        draft.body_md = jf.read()
                except Exception as e:
                    logging.error("读取 JSON 文件失败: %s", e)

            # 合规与渲染（先尝试还原可能的 \uXXXX 转义乱码）
            draft_body_fixed = maybe_unescape_unicode_escapes(draft.body_md)
            draft_summary_fixed = maybe_unescape_unicode_escapes(draft.summary)
            comp = run_basic_checks(draft_body_fixed, industry)
            body_md_clean = comp.replaced_text
            disclaimer = comp.disclaimer
            # 依据微信规则对标题/摘要进行安全截断（标题64字、摘要120字）
            readable_title = humanize_title(topic, "")
            digest_text = draft_summary_fixed or body_md_clean[:160]
            title_limited, digest_limited = enforce_wechat_title_digest(readable_title, digest_text)

            # 优先走 JSON→模板 渲染路径
            html = None
            used_json_layout = False
            from layout_converter import render_json_to_html, ensure_templates, try_parse_content_json
            import os
            data = try_parse_content_json(body_md_clean)
            if data is not None:
                templates_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "templates"))
                ensure_templates(templates_dir)
                uploader = wechat.upload_image_for_content if (wechat and args.wechat) else None
                html_json = render_json_to_html(data, templates_dir, upload_image_func=uploader)
                insert = ""
                if disclaimer:
                    insert += "<div class=\"divider\"></div><div class=\"disclaimer\">" + disclaimer + "</div>"
                insert += "<div class=\"divider\"></div><div class=\"disclaimer\">图源网络，侵删。</div>"
                html = html_json.replace("</article>", insert + "</article>")
                used_json_layout = True
            if not html:
                html = render_wechat_article(title=title_limited, summary=draft.summary, body_md=body_md_clean, disclaimer=disclaimer, footer_note="图源网络，侵删。")
            # 阶段E：将正文图片替换为微信内链 URL（若正文没有图片将跳过）。
            # 注意：如果已使用 JSON→模板路径（图片可能已是微信URL或由上游生成），此处不再重复上传。
            if wechat and args.wechat and not used_json_layout:
                try:
                    html, replaced_cnt = replace_images_with_wechat_urls(html, wechat.upload_image_for_content)
                except Exception as e:
                    logging.warning("图片内链化失败（忽略继续）：%s", e)
                    replaced_cnt = 0

            # 更新 Notion：状态改为“已生成待审”，并在页面追加“正文草稿（自动生成）”块
            update_props = {}
            if status_prop and props.get(status_prop, {}).get("type") == "status":
                try:
                    options = [o.get("name") for o in props[status_prop]["status"]["options"]]
                    if "已生成待审" in options:
                        update_props[status_prop] = {"status": {"name": "已生成待审"}}
                except Exception:
                    pass
            if update_props:
                try:
                    notion.update_page_properties(page_id, update_props)
                except Exception as e:
                    logging.warning("Notion 状态更新失败 %s: %s", page_id, e)

            # 追加正文块（分批避免超限）
            header_block = [{
                "object": "block",
                "type": "heading_2",
                "heading_2": {"rich_text": [{"type": "text", "text": {"content": "正文草稿（自动生成）"}}]},
            }]
            try:
                notion.append_children(page_id, header_block)
                # 将正文转换为 Notion 块：优先使用 JSON → Notion 映射
                if data is not None:
                    from weflow.platforms.notion.client import json_blocks_to_notion_children
                    children = json_blocks_to_notion_children(data)
                else:
                    from weflow.platforms.notion.client import md_to_notion_children
                    children = md_to_notion_children(body_md_clean)
                # 分批发送（Notion 每次最多100块）
                BATCH = 80
                for i in range(0, len(children), BATCH):
                    notion.append_children(page_id, children[i:i+BATCH])
            except Exception as e:
                logging.warning("Notion 追加正文失败 %s: %s", page_id, e)

            # 同步微信草稿
            draft_resp = {}
            if wechat and args.wechat:
                try:
                    # 使用自动占位封面逻辑：交给 weflow.sync.service 中的策略已实现；此处直接上传占位封面
                    # 复制逻辑：若无封面，则生成临时占位图
                    import os
                    from PIL import Image
                    os.makedirs("tmp", exist_ok=True)
                    cover_path = os.path.join("tmp", "auto_cover_2048x1152.jpg")
                    if not os.path.exists(cover_path):
                        img = Image.new("RGB", (2048, 1152), color=(245, 247, 250))
                        img.save(cover_path, format="JPEG", quality=90)
                    thumb_media_id = wechat.add_permanent_material_image(cover_path)

                    # 安全处理作者（经验上作者长度较短，这里做8字符/16字节保守截断）
                    # 作者在微信侧并非必填，这里默认留空以避免 45110
                    author_s = ""

                    # 逐级收缩标题（字符→字节）以确保通过微信限制
                    candidate_titles = [
                        title_limited,
                        safe_truncate_bytes(title_limited, 96),
                        safe_truncate_bytes(title_limited, 64),
                        safe_truncate_bytes(title_limited, 48),
                        safe_truncate_bytes(title_limited, 32),
                        "自动生成稿件",
                    ]
                    last_err: Exception | None = None
                    for ttl in candidate_titles:
                        # 针对摘要，先按字节逐级收缩，失败再置空
                        digest_candidates = [
                            digest_limited,
                            safe_truncate_bytes(digest_limited, 200),
                            safe_truncate_bytes(digest_limited, 160),
                            safe_truncate_bytes(digest_limited, 120),
                            "",
                        ]
                        ok = False
                        for dg in digest_candidates:
                            try:
                                draft_resp = wechat.create_draft(title=ttl, author=author_s, digest=dg, content_html=html, thumb_media_id=thumb_media_id)
                                ok = True
                                break
                            except Exception as e_try:
                                # 若是作者超限，则置空作者后再次尝试同一摘要
                                if "author size out of limit" in str(e_try).lower():
                                    try:
                                        draft_resp = wechat.create_draft(title=ttl, author="", digest=dg, content_html=html, thumb_media_id=thumb_media_id)
                                        ok = True
                                        break
                                    except Exception as e_try3:
                                        last_err = e_try3
                                        continue
                                # 若为摘要或标题超限，将在下一轮更短摘要或更短标题重试
                                last_err = e_try
                                continue
                        if ok:
                            break
                    else:
                        if last_err:
                            raise last_err
                except Exception as e:
                    logging.error("微信草稿创建失败 %s: %s", topic, e)

            created.append({
                "page_id": page_id,
                "title": title_limited,
                "wechat": draft_resp,
            })

        print(json.dumps({"generated": created}, ensure_ascii=False, indent=2))
        return 0

    gn = sub.add_parser("generate-from-notion", help="从 Notion 已立项页面中选TopK生成，并写回 Notion 与微信草稿（阶段D）")
    gn.add_argument("--topk", type=int, default=10, help="生成数量（默认Top10）")
    gn.add_argument("--length", default=1200, help="期望字数提示（默认1200）")
    gn.add_argument("--no-social", action="store_true", help="跳过小红书/微博改写，减少调用耗时")
    gn.add_argument("--wechat", action="store_true", help="是否同步到微信草稿")
    gn.add_argument("--author", default="", help="微信草稿作者名")
    gn.add_argument("--sop", default=None, help="覆盖默认 SOP（文本）")
    gn.add_argument("--sop-file", default=None, help="从文件读取 SOP（优先）")
    gn.add_argument("--json-file", default=None, help="可选：直接从文件读取结构化JSON内容，覆盖生成正文")
    gn.set_defaults(func=cmd_generate_from_notion)

    # 快速测试：以给定标题与图片URL列表创建一条微信草稿（不经 LLM）
    def cmd_quick_draft(args: argparse.Namespace) -> int:
        settings = get_settings()
        _setup_logging(settings.app.log_level)
        if not settings.wechat.appid or not settings.wechat.appsecret:
            print("WECHAT_APPID/WECHAT_APPSECRET 未配置", file=sys.stderr)
            return 2
        wechat = WeChatClient(settings.wechat)

        title = args.title
        # 组装最小 HTML
        imgs = [u.strip() for u in (args.images or "").split(",") if u.strip()]
        body_html = "<p>图片示例：</p>" + "".join([f"<p><img src=\"{u}\" alt=\"img\"></p>" for u in imgs])

        # 安全标题/摘要
        from weflow.utils import humanize_title
        readable_title = humanize_title(title, "")
        from weflow.utils.wechat_limits import enforce_wechat_title_digest, safe_truncate_bytes
        t_limited, d_limited = enforce_wechat_title_digest(readable_title, readable_title)

        # 渲染 + 图片内链化
        html = render_wechat_article(title=t_limited, summary=d_limited, body_md=body_html, disclaimer=None, footer_note="图源网络，侵删。")
        html, replaced_cnt = replace_images_with_wechat_urls(html, wechat.upload_image_for_content, min_width=1920, min_height=1080)

        # 自动封面
        import os
        from PIL import Image
        os.makedirs("tmp", exist_ok=True)
        cover_path = os.path.join("tmp", "auto_cover_2048x1152.jpg")
        if not os.path.exists(cover_path):
            img = Image.new("RGB", (2048, 1152), color=(245, 247, 250))
            img.save(cover_path, format="JPEG", quality=90)
        thumb_media_id = wechat.add_permanent_material_image(cover_path)

        # 逐级标题/摘要重试
        candidate_titles = [t_limited, safe_truncate_bytes(t_limited, 96), safe_truncate_bytes(t_limited, 64), safe_truncate_bytes(t_limited, 48), safe_truncate_bytes(t_limited, 32), "自动生成稿件"]
        digest_candidates = [d_limited, safe_truncate_bytes(d_limited, 200), safe_truncate_bytes(d_limited, 160), safe_truncate_bytes(d_limited, 120), ""]
        draft_resp = {}
        last_err = None
        for ttl in candidate_titles:
            ok = False
            for dg in digest_candidates:
                try:
                    draft_resp = wechat.create_draft(title=ttl, author="", digest=dg, content_html=html, thumb_media_id=thumb_media_id)
                    ok = True
                    break
                except Exception as e_try:
                    last_err = e_try
                    continue
            if ok:
                break
        if not draft_resp:
            print(json.dumps({"error": str(last_err)}, ensure_ascii=False, indent=2))
            return 1
        print(json.dumps({"wechat": draft_resp, "replaced": replaced_cnt}, ensure_ascii=False, indent=2))
        return 0

    qd = sub.add_parser("quick-draft", help="快速测试：输入标题与图片URL，直接创建微信草稿（含图片内链化）")
    qd.add_argument("--title", required=True, help="草稿标题")
    qd.add_argument("--images", required=True, help="图片URL，逗号分隔")
    qd.set_defaults(func=cmd_quick_draft)

    # 微信草稿列表：用于确认是否写入到期望的账号草稿箱
    def cmd_list_drafts(args: argparse.Namespace) -> int:
        settings = get_settings()
        _setup_logging(settings.app.log_level)
        if not settings.wechat.appid or not settings.wechat.appsecret:
            print("WECHAT_APPID/WECHAT_APPSECRET 未配置", file=sys.stderr)
            return 2
        wechat = WeChatClient(settings.wechat)
        data = wechat.list_drafts(offset=args.offset, count=args.count, no_content=1)
        items = data.get("item", [])
        out = []
        for it in items:
            content = it.get("content", {})
            arts = content.get("news_item", [])
            if arts:
                art = arts[0]
                out.append({
                    "media_id": it.get("media_id"),
                    "title": art.get("title"),
                    "update_time": it.get("update_time"),
                })
        print(json.dumps({"total": data.get("total_count"), "items": out}, ensure_ascii=False, indent=2))
        return 0

    ld = sub.add_parser("wechat-drafts", help="列出公众号草稿箱，便于确认是否写入正确账号")
    ld.add_argument("--offset", type=int, default=0)
    ld.add_argument("--count", type=int, default=10)
    ld.set_defaults(func=cmd_list_drafts)

    # 关键词种子立项：NewsAPI+RSS过滤并行召回→聚类评分→生成初步大纲→写入 Notion
    def cmd_seed_by_keywords(args: argparse.Namespace) -> int:
        settings = get_settings()
        _setup_logging(settings.app.log_level)

        if not settings.notion.token or not settings.notion.database_id:
            print("NOTION_TOKEN/NOTION_DATABASE_ID 未配置", file=sys.stderr)
            return 2
        notion = NotionClient(settings.notion.token)

        # LLM provider（用于大纲）
        if settings.llm.provider in ("openai", "deepseek"):
            if not settings.llm.openai_api_key:
                print("OPENAI_API_KEY not set", file=sys.stderr)
                return 2
            import os as _os
            if settings.llm.provider == "deepseek" and not settings.llm.openai_base_url:
                _os.environ.setdefault("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
            provider = OpenAIChatProvider(api_key=settings.llm.openai_api_key, model=settings.llm.openai_model)
        else:
            provider = MockLLMProvider()
        generator = ArticleGenerator(provider=provider)

        # YAML 权威白名单
        auth_map = {}
        if getattr(args, "sources_file", None) and os.path.exists(args.sources_file):
            _, auth_map = load_sources_yaml(args.sources_file)
        if auth_map:
            set_authority_weights(auth_map)

        # 关键词解析与扩展
        raw_kw = args.keywords or ""
        groups = [g.strip() for g in raw_kw.split(";") if g.strip()]
        if not groups:
            print("--keywords 为空", file=sys.stderr)
            return 2
        synonyms = {}
        syn_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "synonyms.yaml"))
        try:
            import yaml  # type: ignore
            if os.path.exists(syn_path):
                with open(syn_path, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                    if isinstance(data, dict):
                        synonyms = {str(k): list(v) for k, v in data.items() if isinstance(v, list)}
        except Exception:
            pass
        def expand_token(tok: str) -> list[str]:
            s = synonyms.get(tok, [])
            return [tok] + [x for x in s if isinstance(x, str)]

        fallback_en = {
            "半导体": "semiconductor",
            "算力": "compute",
            "数码": "consumer electronics",
            "电动汽车": "electric vehicle",
        }

        # NewsAPI 召回
        if not settings.news.newsapi_key:
            print("NEWSAPI_KEY 未配置", file=sys.stderr)
            return 2
        naf = NewsAPIFetcher(settings.news.newsapi_key)
        items_all = []
        for g in groups:
            toks = [t.strip() for t in g.split("+") if t.strip()]
            if not toks:
                continue
            parts = []
            for t in toks:
                ex = expand_token(t)
                parts.append("( " + " OR ".join([f'"{x}"' for x in ex]) + " )")
            q = " AND ".join(parts)
            try:
                items = naf.search(q, hours=args.hours, limit=args.limit, language="zh")
                # 若 AND 查询召回为0，退回为 OR 以提高召回
                if not items and len(parts) > 1:
                    q_or = " OR ".join(parts)
                    items = naf.search(q_or, hours=args.hours, limit=args.limit, language="zh")
                # 若中文仍为空，尝试英文通道
                if not items:
                    items = naf.search(q, hours=args.hours, limit=args.limit, language="en")
                if not items and len(parts) > 1:
                    q_or = " OR ".join(parts)
                    items = naf.search(q_or, hours=args.hours, limit=args.limit, language="en")
                # 仍为空：采用保守英文简化词（短 AND）
                if not items and len(toks) >= 2:
                    short = []
                    for t in toks:
                        short.append(f'"{fallback_en.get(t, t)}"')
                    q_short = " AND ".join(short)
                    items = naf.search(q_short, hours=args.hours, limit=args.limit, language="en")
                items_all.extend(items)
            except Exception as e:
                logging.warning("NewsAPI 查询失败(%s): %s", g, e)

        # Fallback：RSS 关键词过滤
        for src in DEFAULT_RSS_SOURCES:
            fetcher = RSSFetcher(name=src["name"], url=src["url"])  # RSS 抓取器实例
            try:
                rss_items = fetcher.fetch(limit=min(50, args.limit), hours=args.hours)
                for it in rss_items:
                    t = (it.title or "").lower()
                    if any(all(tok.strip().lower() in t for tok in g.split("+")) for g in groups):
                        items_all.append(it)
            except Exception as e:
                logging.warning("RSS 回退失败 %s: %s", src["name"], e)

        if not items_all:
            print(json.dumps({"error": "未召回任何候选"}, ensure_ascii=False))
            return 1

        # 抽取正文
        extracted = []
        url_time: dict[str, str] = {}
        for it in items_all:
            try:
                art = extract_from_url(it.url)
                text = art.text or (it.summary or "")
                title = humanize_title(art.title or it.title, it.url)
            except Exception:
                text = (it.summary or "")
                title = humanize_title(it.title, it.url)
            if it.published_at:
                url_time[it.url] = it.published_at
            extracted.append((it.source, it.url, title, text))

        clusters = build_clusters(extracted, threshold=args.threshold)
        # 评分
        infos = []
        import datetime as dt
        from dateutil import parser as dateparser
        max_size = max((len(c.items) for c in clusters), default=1)
        def recency_hours(u: str) -> float:
            tstr = url_time.get(u)
            if not tstr:
                return args.max_hours
            try:
                t = dateparser.parse(tstr)
                return max(0.0, (dt.datetime.utcnow().replace(tzinfo=dt.timezone.utc) - t).total_seconds() / 3600.0)
            except Exception:
                return args.max_hours
        for c in clusters:
            rep = c.representative()
            cat = classify_category(rep.title, rep.text)
            info = ClusterInfo(
                cluster_id=c.cluster_id,
                title=rep.title,
                url=rep.url,
                sources=[x.source for x in c.items],
                category=cat,
                recency_hours=recency_hours(rep.url),
                size=len(c.items),
                text=rep.text,
            )
            sr = score_cluster(info, max_size=max_size, max_hours=args.max_hours)
            infos.append((info, sr.hot, sr.risk))

        infos.sort(key=lambda x: x[1], reverse=True)
        topk = infos[: args.topk]

        # 写入 Notion：附初步大纲
        created = []
        for info, hot, risk in topk:
            c = next(c for c in clusters if c.cluster_id == info.cluster_id)
            urls = [x.url for x in c.items]
            outline = generator.provider.generate(
                LLMRequest(
                    system_prompt=prompts.SOP_SYSTEM_PROMPT,
                    user_prompt=prompts.OUTLINE_PROMPT_TEMPLATE.format(
                        topic=info.title, industry=info.category, style_hint="专业、克制、事实优先", sources=", ".join(urls[:6])
                    ),
                    temperature=0.4,
                )
            ).text.strip()
            plan = Plan(
                cluster_id=info.cluster_id,
                title=humanize_title(info.title, info.url),
                url=info.url,
                category=info.category,
                hot=hot,
                risk=risk,
                sources=urls[:10],
                tags=["关键词立项"],
                keywords=groups,
            )
            try:
                resp = create_notion_plan_page(notion, settings.notion.database_id, plan)
                page_id = resp.get("id")
                header = [{
                    "object": "block",
                    "type": "heading_2",
                    "heading_2": {"rich_text": [{"type": "text", "text": {"content": "初步大纲（自动）"}}]},
                }]
                notion.append_children(page_id, header)
                from weflow.platforms.notion.client import md_to_notion_children
                ch = md_to_notion_children(outline)
                BATCH = 80
                for i in range(0, len(ch), BATCH):
                    notion.append_children(page_id, ch[i:i+BATCH])
                created.append({"id": page_id, "url": resp.get("url"), "title": info.title[:80]})
            except Exception as e:
                logging.error("Notion 立项失败 %s: %s", info.title, e)

        print(json.dumps({"created": created}, ensure_ascii=False, indent=2))
        return 0

    sbk = sub.add_parser("seed-by-keywords", help="关键词检索→聚类评分→大纲→写入 Notion 选题中心")
    sbk.add_argument("--keywords", required=True, help="以分号分组，组内用+表示AND，如：半导体+HBM;算力+GPU")
    sbk.add_argument("--hours", type=int, default=12)
    sbk.add_argument("--limit", type=int, default=60)
    sbk.add_argument("--topk", type=int, default=10)
    sbk.add_argument("--threshold", type=int, default=8, help="聚类阈值")
    sbk.add_argument("--max-hours", type=int, default=48)
    sbk.add_argument("--sources-file", default="sources.yaml")
    sbk.set_defaults(func=cmd_seed_by_keywords)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
