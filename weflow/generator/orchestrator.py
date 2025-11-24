from __future__ import annotations

"""
生成编排（Orchestrator）：
- 负责组织多阶段生成：大纲 → 正文 → 摘要/标题候选。
- 可注入 SOP 提示词（system prompt），并按行业与风格进行微调。
"""

from dataclasses import dataclass
from typing import Optional, List
import json as _json
import re

from weflow.llm.provider import LLMProvider, LLMRequest
from . import prompts


@dataclass
class ArticleDraft:
    """用来在内存中承载一次生成的产物（大纲、正文、摘要、标题候选）。"""
    topic: str
    industry: str
    outline_md: str
    body_md: str
    summary: str
    title_candidates: list[str]
    xhs_text: str | None = None
    weibo_text: str | None = None


class ArticleGenerator:
    def __init__(self, provider: LLMProvider, style_hint: str = "专业、克制、事实优先") -> None:
        # 保存 LLM 提供方和风格提示（影响语气与结构）
        self.provider = provider
        self.style_hint = style_hint

    def generate(self, topic: str, industry: str, sop_prompt: Optional[str] = None, sources: Optional[List[str]] = None, fast: bool = False, with_social: bool = True, length_hint: int = 3000) -> ArticleDraft:
        """按固定流水线进行文章生成。
        步骤：
        1) 生成大纲（OUTLINE）
        2) 基于大纲生成正文（DRAFT）
        3) 生成摘要与标题候选（SUMMARY）
        """
        system_prompt = sop_prompt or prompts.SOP_SYSTEM_PROMPT

        # 1) 大纲生成
        src_text = ", ".join(sources) if sources else ""

        if fast:
            # 快速模式：仅生成一段+两条要点，减少调用与时延
            fast_req = LLMRequest(
                system_prompt=system_prompt,
                user_prompt=prompts.FAST_DRAFT_TEMPLATE.format(
                    topic=topic, industry=industry, style_hint=self.style_hint
                ),
                temperature=0.3,
            )
            body_md = self.provider.generate(fast_req).text.strip()
            # 用 body 作为简短摘要
            summary = body_md.splitlines()[0] if body_md else topic
            title_candidates = [topic]
            return ArticleDraft(
                topic=topic,
                industry=industry,
                outline_md="(fast mode)",
                body_md=body_md,
                summary=summary,
                title_candidates=title_candidates,
                xhs_text=None,
                weibo_text=None,
            )

        outline_req = LLMRequest(
            system_prompt=system_prompt,
            user_prompt=prompts.OUTLINE_PROMPT_TEMPLATE.format(
                topic=topic, industry=industry, style_hint=self.style_hint, sources=src_text
            ),
            temperature=0.4,
        )
        outline = self.provider.generate(outline_req).text.strip()

        # 2) 正文生成：优先输出结构化 JSON（若失败回退 Markdown）
        body_md = ""
        try:
            json_req = LLMRequest(
                system_prompt=system_prompt,
                user_prompt=prompts.JSON_BLOCKS_PROMPT_TEMPLATE.format(
                    topic=topic, industry=industry, style_hint=self.style_hint, outline=outline, sources=src_text
                ),
                temperature=0.3,
                json_response=True,  # 优先请求纯 JSON
            )
            json_text = self.provider.generate(json_req).text.strip()
            # 某些模型可能仍返回文本，需要提取 JSON 主体
            try:
                data = _json.loads(json_text)
            except Exception:
                m = re.search(r"(\[.*\])", json_text, re.S)
                if m:
                    data = _json.loads(m.group(1))
                else:
                    raise
            if isinstance(data, list) and all(isinstance(x, dict) and "type" in x for x in data):
                body_md = _json.dumps(data, ensure_ascii=False)
        except Exception:
            body_md = ""

        if not body_md:
            draft_req = LLMRequest(
                system_prompt=system_prompt,
                user_prompt=prompts.DRAFT_PROMPT_TEMPLATE.format(
                    topic=topic, industry=industry, style_hint=self.style_hint, outline=outline, sources=src_text, length_hint=length_hint
                ),
                temperature=0.4,
            )
            body_md = self.provider.generate(draft_req).text.strip()

        # 2.5) 自检清单 → 补强重写（一次迭代）
        def _try_json(s: str):
            try:
                return _json.loads(s)
            except Exception:
                return None
        is_json = isinstance(_try_json(body_md), list)
        try:
            checklist = self.provider.generate(
                LLMRequest(
                    system_prompt=system_prompt,
                    user_prompt=prompts.SELF_REVIEW_PROMPT.format(topic=topic, industry=industry, sources=src_text, content=body_md),
                    temperature=0.2,
                )
            ).text.strip()
            if is_json:
                improve = self.provider.generate(
                    LLMRequest(
                        system_prompt=system_prompt,
                        user_prompt=prompts.IMPROVE_JSON_PROMPT.format(checklist=checklist, content=body_md),
                        temperature=0.3,
                        json_response=True,
                    )
                ).text.strip()
                # 验证 JSON 格式
                try:
                    data = _json.loads(improve)
                    if isinstance(data, list):
                        body_md = _json.dumps(data, ensure_ascii=False)
                except Exception:
                    pass
            else:
                improve = self.provider.generate(
                    LLMRequest(
                        system_prompt=system_prompt,
                        user_prompt=prompts.IMPROVE_MD_PROMPT.format(checklist=checklist, content=body_md),
                        temperature=0.3,
                    )
                ).text.strip()
                if improve:
                    body_md = improve
        except Exception:
            # 自检/重写失败则继续使用原文
            pass

        # 3) 摘要与标题候选生成（基于正文生成，避免与主题不一致）
        def _flatten_for_summary(md_or_json: str) -> str:
            # 若是 JSON 块数组，拼接可读文本；否则对 Markdown 做轻量去标记。
            try:
                data = _json.loads(md_or_json)
                if isinstance(data, list):
                    buf: list[str] = []
                    for it in data:
                        if not isinstance(it, dict):
                            continue
                        t = it.get("type")
                        if t in ("h2", "h3", "p", "blockquote", "list_item"):
                            c = it.get("content") or ""
                            if c:
                                buf.append(str(c))
                        elif t == "image":
                            cap = it.get("caption") or it.get("prompt")
                            if cap:
                                buf.append(str(cap))
                    return "\n".join(buf)
            except Exception:
                pass
            # 轻量 Markdown 清理
            s = md_or_json
            s = re.sub(r"^\s*#{1,6}\s*", "", s, flags=re.M)  # 去标题井号
            s = re.sub(r"^\s*[-*+]\s+", "", s, flags=re.M)    # 去无序列表标记
            s = re.sub(r"`{3}[\s\S]*?`{3}", "", s)            # 去代码块
            s = re.sub(r"[`*_]", "", s)                         # 去粗斜体标记
            return s

        flat = _flatten_for_summary(body_md)
        # 控制输入体量，避免超长；保留开头 1200 字符供摘要参考
        flat = flat[:1200]
        summary_req = LLMRequest(
            system_prompt=system_prompt,
            user_prompt=prompts.SUMMARY_PROMPT_TEMPLATE + "\n\n正文如下（用于摘要）：\n" + flat,
            temperature=0.3,
        )
        summary_payload = self.provider.generate(summary_req).text.strip()

        # 简单提取标题候选：取前三行（若不足，用主题兜底）
        lines = [l.strip("- ") for l in summary_payload.splitlines() if l.strip()]
        title_candidates = lines[:3] if len(lines) >= 3 else [lines[0] if lines else topic]
        summary = summary_payload

        # 4) 多平台改写：小红书与微博文案
        xhs_text = None
        weibo_text = None
        if with_social:
            xhs_text = self.provider.generate(
                LLMRequest(system_prompt=system_prompt, user_prompt=prompts.XHS_PROMPT_TEMPLATE, temperature=0.5)
            ).text.strip()
            weibo_text = self.provider.generate(
                LLMRequest(system_prompt=system_prompt, user_prompt=prompts.WEIBO_PROMPT_TEMPLATE, temperature=0.5)
            ).text.strip()

        return ArticleDraft(
            topic=topic,
            industry=industry,
            outline_md=outline,
            body_md=body_md,
            summary=summary,
            title_candidates=title_candidates,
            xhs_text=xhs_text,
            weibo_text=weibo_text,
        )
