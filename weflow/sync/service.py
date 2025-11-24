from __future__ import annotations

"""
端到端同步服务：
- 串联生成（LLM）→ 合规 → 渲染 → 同步微信草稿与 Notion 页面的完整流程。
- 返回汇总结果，方便在 CLI 或服务端记录与展示。
"""

import logging
from dataclasses import dataclass
from typing import List, Optional, Dict

from weflow.config import Settings
from weflow.generator.orchestrator import ArticleGenerator, ArticleDraft
from weflow.compliance.checks import run_basic_checks
from weflow.render.wechat_html import render_wechat_article
from weflow.platforms.wechat.client import WeChatClient
from weflow.platforms.notion.client import NotionClient, md_to_notion_children
import json as _json
import os as _os
from layout_converter import render_json_to_html, ensure_templates, try_parse_content_json


logger = logging.getLogger(__name__)


@dataclass
class GenerateOptions:
    """运行流水线所需的配置与选项。"""
    topic: str
    industry: str
    author: str = ""
    sop_prompt: Optional[str] = None
    title_override: Optional[str] = None
    cover_image_path: Optional[str] = None
    upload_images: List[str] = None  # 预留：正文内图片列表，未来可替换 <img src> 为微信内链URL
    sync_wechat: bool = True
    sync_notion: bool = True
    sources: List[str] | None = None  # 参考网址列表（用于更准确信息）
    fast: bool = False  # 是否启用快速模式（更短的生成，便于连通性测试）
    with_social: bool = True  # 是否生成小红书/微博文案
    length_hint: int = 3000  # 期望字数（影响提示词，不做强校验）


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节数安全截断字符串，避免半个汉字造成解码错误。"""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    cut = data[:max_bytes]
    # 回退到合法的 UTF-8 边界
    while True:
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]


def _make_digest(summary: str) -> str:
    """生成微信草稿的摘要（digest），限制在约 120 字节以内。"""
    s = summary.replace("\n", " ").strip()
    # 微信对摘要（digest）长度限制严格，按字节截断更稳妥
    return _truncate_utf8_bytes(s, 120)


def _choose_category(title: str, summary: str, body_md: str, industry: str) -> str:
    """基于主题/摘要/正文与行业提示，粗粒度地选择 Notion 的“类别”。
    规则优先级：金融 > AI > 科技。
    - 金融：出现财报/股价/投融资等金融关键词，或行业提示为金融。
    - AI：出现 AI/大模型/ChatGPT/LLM/英伟达 等关键词。
    - 科技：默认兜底；或出现芯片/半导体/台积电等关键词但无强金融信号。
    """
    text = " ".join([title or "", summary or "", body_md or ""]).lower()
    # 关键词表（可在后续迁移到配置）
    ai_kw = [
        "ai", "人工智能", "大模型", "llm", "chatgpt", "gpt", "多模态", "生成式",
        "推理", "训练", "transformer", "rag", "英伟达", "nvidia", "deepseek", "openai",
        "h100", "h200", "cuda", "npu", "tpu"
    ]
    fin_kw = [
        "财报", "营收", "净利润", "同比", "环比", "估值", "市值", "股价", "涨跌", "融资", "ipo",
        "并购", "回购", "分红", "收益率", "券商", "基金", "etf", "美股", "港股", "a股"
    ]
    semi_kw = [
        "芯片", "半导体", "台积电", "晶圆", "制程", "光刻", "asml", "hbm", "risc-v", "arm"
    ]

    def count_any(words: list[str]) -> int:
        c = 0
        for w in words:
            if w in text:
                c += 1
        return c

    ai = count_any(ai_kw)
    fin = count_any(fin_kw)
    tech = count_any(semi_kw)

    # 行业提示加权
    if industry.lower() in ("finance", "金融"):
        fin += 2
    elif industry.lower() in ("semiconductor", "半导体"):
        tech += 2
        ai += 1
    elif industry.lower() in ("tech", "科技"):
        ai += 1

    if fin >= max(ai, tech) and fin >= 1:
        return "金融"
    if ai >= 1:
        return "AI"
    return "科技"


def run_pipeline(
    settings: Settings,
    generator: ArticleGenerator,
    wechat: Optional[WeChatClient] = None,
    notion: Optional[NotionClient] = None,
    options: Optional[GenerateOptions] = None,
) -> Dict:
    """执行完整流程并返回结果字典。
    包含：生成文本、合规命中、HTML、微信草稿响应、Notion 页面响应（或错误信息）。
    """
    assert options, "options required"

    # 1) Generate draft via LLM (SOP prompt)
    draft: ArticleDraft = generator.generate(options.topic, options.industry, options.sop_prompt, options.sources, options.fast, options.with_social, options.length_hint)
    title = options.title_override or (draft.title_candidates[0] if draft.title_candidates else draft.topic)

    # 2) Compliance & disclaimer
    comp = run_basic_checks(draft.body_md, options.industry)
    body_md_clean = comp.replaced_text
    disclaimer = comp.disclaimer

    # 3) Render WeChat-friendly HTML（支持 JSON→模板 渲染）
    html = None
    data = try_parse_content_json(body_md_clean)
    if data is not None:
        templates_dir = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), "..", "templates"))
        ensure_templates(templates_dir)
        uploader = wechat.upload_image_for_content if (wechat and options.sync_wechat) else None
        html_json = render_json_to_html(data, templates_dir, upload_image_func=uploader)
        insert = ""
        if disclaimer:
            insert += "<div class=\"divider\"></div><div class=\"disclaimer\">" + disclaimer + "</div>"
        insert += "<div class=\"divider\"></div><div class=\"disclaimer\">图源网络，侵删。</div>"
        html = html_json.replace("</article>", insert + "</article>")
    if not html:
        # 回退到 Markdown 渲染路径
        html = render_wechat_article(title=title, summary=draft.summary, body_md=body_md_clean, disclaimer=disclaimer, footer_note="图源网络，侵删。")
    # 将摘要置空以避免微信对 description/digest 的严格字节限制报错（后续可再优化）。
    digest = ""

    # 3.1) 选择 Notion 分类（类别）
    category_name = _choose_category(title, draft.summary, body_md_clean, options.industry)

    result: Dict = {
        "title": title,
        "summary": draft.summary,
        "digest": digest,
        "industry": options.industry,
        "category": category_name,
        "body_md": body_md_clean,
        "html": html,
        "sensitive_hits": comp.sensitive_hits,
        "xhs_text": draft.xhs_text,
        "weibo_text": draft.weibo_text,
        "wechat": {},
        "notion": {},
    }

    # 4) Sync to WeChat (draft only)
    if options.sync_wechat and wechat:
        thumb_media_id = None
        # 若未提供封面，则自动生成一张 2048x1152 的占位封面，满足“≥2K”的要求
        try:
            cover_path = options.cover_image_path
            if not cover_path:
                import os
                from PIL import Image

                os.makedirs("tmp", exist_ok=True)
                cover_path = os.path.join("tmp", "auto_cover_2048x1152.jpg")
                if not os.path.exists(cover_path):
                    img = Image.new("RGB", (2048, 1152), color=(245, 247, 250))
                    img.save(cover_path, format="JPEG", quality=90)
            thumb_media_id = wechat.add_permanent_material_image(cover_path)
            logger.info("Uploaded cover image, media_id=%s", thumb_media_id)
        except Exception as e:
            logger.warning("Cover upload failed (will try create draft without cover): %s", e)
        try:
            draft_resp = wechat.create_draft(
                title=title,
                author=options.author,
                digest=digest,
                content_html=html,
                thumb_media_id=thumb_media_id,
            )
            result["wechat"] = draft_resp
        except Exception as e:
            logger.error("WeChat draft failed: %s", e)
            result["wechat"] = {"error": str(e)}

    # 5) Sync to Notion (mirror copy)
    if options.sync_notion and notion:
        try:
            # 读取数据库属性，动态匹配字段名
            db = notion.get_database(settings.notion.database_id)
            db_props = db.get("properties", {})
            title_prop = None
            for k, v in db_props.items():
                if v.get("type") == "title":
                    title_prop = k
                    break
            if not title_prop:
                title_prop = "文档名称"  # 兜底

            props = {title_prop: {"title": [{"text": {"content": title}}]}}

            # 类别（优先中文“类别”，找不到则退回 Industry），根据属性类型动态选择 select 或 multi_select
            def fill_category(prop_name: str, value_name: str) -> bool:
                meta = db_props.get(prop_name)
                if not meta:
                    return False
                ptype = meta.get("type")
                if ptype == "select":
                    props[prop_name] = {"select": {"name": value_name}}
                    return True
                if ptype == "multi_select":
                    props[prop_name] = {"multi_select": [{"name": value_name}]}
                    return True
                return False

            if not fill_category("类别", category_name):
                fill_category("Industry", category_name)

            # 状态（优先中文“状态”）。状态选项是预置的，如无匹配值则跳过设置，避免 400 错误
            def has_status_option(meta: dict, name: str) -> bool:
                try:
                    for opt in meta.get("status", {}).get("options", []):
                        if opt.get("name") == name:
                            return True
                except Exception:
                    pass
                return False

            if "状态" in db_props and db_props["状态"].get("type") == "status":
                # 尝试用“草稿”，若不存在，跳过
                if has_status_option(db_props["状态"], "草稿"):
                    props["状态"] = {"status": {"name": "草稿"}}
            elif "Status" in db_props and db_props["Status"].get("type") == "status":
                if has_status_option(db_props["Status"], "Drafted"):
                    props["Status"] = {"status": {"name": "Drafted"}}

            # 将正文转换为 Notion 的内容块（优先 JSON → Notion）
            try:
                data_for_notion = try_parse_content_json(draft.body_md)
            except Exception:
                data_for_notion = None
            if data_for_notion is not None:
                from weflow.platforms.notion.client import json_blocks_to_notion_children
                children = json_blocks_to_notion_children(data_for_notion)
            else:
                children = md_to_notion_children(draft.body_md)
            # 追加小红书/微博文案，便于在 Notion 中统一管理
            if draft.xhs_text:
                children.extend([
                    {
                        "object": "block",
                        "type": "heading_2",
                        "heading_2": {"rich_text": [{"type": "text", "text": {"content": "小红书文案"}}]},
                    },
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {"rich_text": [{"type": "text", "text": {"content": draft.xhs_text}}]},
                    },
                ])
            if draft.weibo_text:
                children.extend([
                    {
                        "object": "block",
                        "type": "heading_2",
                        "heading_2": {"rich_text": [{"type": "text", "text": {"content": "微博文案"}}]},
                    },
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {"rich_text": [{"type": "text", "text": {"content": draft.weibo_text}}]},
                    },
                ])
            notion_resp = notion.create_page(settings.notion.database_id, title=title, properties=props, children=children)
            result["notion"] = notion_resp
        except Exception as e:
            logger.error("Notion sync failed: %s", e)
            result["notion"] = {"error": str(e)}

    return result
