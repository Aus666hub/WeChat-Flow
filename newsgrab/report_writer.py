from __future__ import annotations

"""
Report writer: convert ReportPlan into a full Markdown daily report via LLM.

Notes
- This module only performs prompt assembly and LLM invocation.
- No CLI wiring, Notion/Firecrawl access, or other I/O here.
"""

from typing import Optional, Dict, Any
from datetime import datetime
import json
import os

from .report_models import ReportPlan, ReportConfig, ReportDraft
from .config import Settings

# Prefer existing unified LLM provider used in this repository
from weflow.llm.openai_provider import OpenAIChatProvider
from weflow.llm.provider import LLMRequest, LLMProvider


def _ensure_llm_client(settings: Settings, llm_client: Optional[object]) -> LLMProvider:
    """Build or validate an OpenAI-compatible chat client.

    - If llm_client is provided and implements generate(req), return it.
    - Else, construct OpenAIChatProvider using Settings.
    - Respect settings.openai_base_url by exporting OPENAI_BASE_URL env var.
    """
    # If an external client was provided, trust it as an LLMProvider-like object
    if llm_client is not None:
        # best-effort protocol check
        if not hasattr(llm_client, "generate"):
            raise RuntimeError("llm_client must implement generate(req: LLMRequest)")
        return llm_client  # type: ignore[return-value]

    api_key = getattr(settings, "openai_api_key", None)
    model = getattr(settings, "openai_model", None) or "deepseek-chat"
    base = getattr(settings, "openai_base_url", None)
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is missing in Settings for report writer")
    # Propagate base URL to provider via env var; default to DeepSeek when not provided
    if base:
        os.environ["OPENAI_BASE_URL"] = str(base)
    else:
        os.environ.setdefault("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
    return OpenAIChatProvider(api_key=api_key, model=str(model))


def _build_system_prompt() -> str:
    return (
        "你是一名严谨的科技/财经新闻编辑，擅长用中文写每日科技热点简报。\n"
        "读者是对科技、半导体、美股等话题有一定基础的从业者或投资者。\n"
        "写作要求：\n"
        "- 结构清晰，有主次、有层级标题；\n"
        "- 语言自然流畅，尽量减少 AI 腔，不要使用‘作为一个AI模型’等说法；\n"
        "- 避免夸张和煽情，不给出具体投资建议，不使用‘梭哈’‘必涨’等词；\n"
        "- 严格基于我提供的结构化数据进行归纳和表述，不要凭空捏造新的事实、数据或新闻事件；\n"
        "- 如果某个话题或文章的信息不全，可以用模糊说法（例如‘有分析指出’‘部分观点认为’），但不要虚构具体数字或完全不存在的事件。"
    )


def _plan_to_json(plan: ReportPlan) -> str:
    """Serialize ReportPlan to JSON for prompt embedding, keeping Chinese characters."""
    try:
        data: Dict[str, Any] = plan.model_dump()
    except Exception:
        data = plan.dict()  # pydantic v1 fallback
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _build_user_prompt(plan: ReportPlan, config: ReportConfig) -> str:
    plan_json = _plan_to_json(plan)
    return f"""
你现在的任务是：根据我提供的“热点分析结果”，用中文写一篇《科技热点日报》。

这份日报的定位：
- 面向关注科技/半导体/美股的读者；
- 覆盖最近 {plan.window_days} 天（{plan.date_range_start} ~ {plan.date_range_end}）的主要热点话题；
- 基于我们已经选好的话题与代表资讯做总结和归纳，不做额外事实扩展。

请严格按照下面的结构，用 Markdown 输出全文（不要添加多余解释）：

1. 标题
   - 使用一级标题：`# 科技热点日报 · {plan.date_range_end}`。
   - 如果 ReportConfig.profile_name 指明了更细领域（例如“半导体”），可以写成 `# {config.profile_name} · {plan.date_range_end}`。

2. 抬头信息（Meta 区）
   - 一小段 2~3 句的文字，说明：
     - 本报告覆盖的时间窗口（例如“过去 24 小时”或“最近 7 天”）；
     - 大致选题范围（例如：半导体、AI、大型科技公司等）；
     - 主要数据来源（使用我给出的 main_sources 列表，不要编造新的来源）。
   - 这一段重点告诉读者：这是什么报告、时间范围是什么、数据从哪里来。

3. 今日概览（Summary）
   - 使用二级标题：`## 今日概览`。
   - 写一段 3~5 句的“整体观察”，要求：
     - 概述本期热点大致集中在哪些主题（结合 overview_stats.sectors_breakdown 和 top_topics_brief）。
     - 简要提及 2~3 个最重要的话题（使用 display_name 和简要描述该话题的关注点，例如“英伟达：围绕数据中心GPU和AI算力的讨论持续升温”）。
     - 不展开细节，不逐条列出所有文章，只做全局总结。

4. 今日热点话题 Top N
   - 使用二级标题：`## 今日热点话题`。
   - 对 ReportPlan.topics 列表中的每个话题，按 rank 顺序生成一个三级小节。
   - 每个话题小节建议结构如下：

     ### {{序号}}、{{display_name}}：{{一句话小标题}}

     **1. 核心结论**

     - 一小段 3~6 句的话，总结过去 {plan.window_days} 天围绕这个话题的主要讨论点和行业/市场关注点。
     - 尽量用自己的话重写，结合该话题下文章的标题和 summary。
     - 不要简单拼接标题，也不要写成流水账。

     **2. 关键信息要点**

     - 用 2~4 条 bullet，总结该话题下代表文章里的重要信息或不同视角。
     - 每条要点 1~2 句即可，重点是“信息密度”和“理解友好”。

     **3. 代表资讯**

     - 根据我提供的 `articles` 列表，为每篇代表文章生成一条信息，例如：
       1. 《标题A》（来源 + 日期）—— 用一句话概括这篇文章的核心内容；
       2. 《标题B》（来源 + 日期）—— 同上。
     - 标题使用 ArticlePlan.title；
     - 来源使用 ArticlePlan.source_name（域名或公众号名，不要编造）；
     - 日期使用 ArticlePlan.publish_time（若为空则可以省略日期展示）；
     - 一句话概括基于 ArticlePlan.summary 或标题改写，不要虚构新的事实。

5. 延伸观察 / 小结
   - 使用二级标题：`## 延伸观察`。
   - 写一段 3~6 句的文字，从全局视角做一个简短小结，例如：
     - 哪些领域的话题（如半导体、AI、高端制造）占比更高；
     - 是否有持续升温的老话题，以及有没有出现新的子话题；
     - 对普通关注科技/投资的人来说，本期需要重点留意哪些风险或不确定性。
   - 注意：保持中性，不给出具体买卖建议，不使用绝对化措辞。

6. 附录：代表资讯列表（如果适用）
   - 如果 ReportPlan.appendix_items 非空，可以使用二级标题：`## 附录：代表资讯列表`。
   - 按话题分组，列出简洁清单。例如：

     - {{话题名1}}
       1. 《标题A》（来源，日期） - URL（如存在）
       2. 《标题B》（来源，日期） - URL（如存在）

     - {{话题名2}}
       1. ...

   - 如果 appendix_items 为空，或者话题和代表资讯非常少，可以省略附录部分。

---

下面是你可以使用的结构化数据 ReportPlan（JSON 格式）。\n你需要严格基于这些数据进行归纳，不要添加不存在的事实或新闻事件：

```json
{plan_json}
```

请根据以上结构和数据，输出一篇完整的 Markdown 日报文本，不要输出额外解释说明。
"""


def generate_daily_report_markdown(
    plan: ReportPlan,
    config: ReportConfig,
    settings: Settings,
    llm_client: Optional[object] = None,
) -> ReportDraft:
    """Generate a Markdown daily report using an OpenAI-compatible LLM.

    - Assembles system/user prompts per the specified structure.
    - Uses Settings to configure the OpenAI-compatible client when llm_client is None.
    - Returns a ReportDraft containing the full Markdown.
    """
    provider = _ensure_llm_client(settings, llm_client)

    system_prompt = _build_system_prompt()
    user_prompt = _build_user_prompt(plan, config)

    req = LLMRequest(system_prompt=system_prompt, user_prompt=user_prompt, temperature=0.7)
    try:
        resp = provider.generate(req)
        markdown_text = (resp.text or "").strip()
    except Exception as e:
        raise RuntimeError(f"LLM 调用失败：{e}") from e

    if not markdown_text:
        raise RuntimeError("LLM 返回空内容，无法生成日报正文")

    draft = ReportDraft(
        profile_name=plan.profile_name,
        window_days=plan.window_days,
        date_range_start=plan.date_range_start,
        date_range_end=plan.date_range_end,
        generated_at=plan.generated_at if isinstance(plan.generated_at, datetime) else datetime.utcnow(),
        markdown=markdown_text,
        sections=[],
    )
    return draft


if __name__ == "__main__":
    # Minimal smoke test with a dummy client (no network).
    from dataclasses import dataclass
    from datetime import date
    from newsgrab.report_models import TopicSectionPlan, ArticlePlan, OverviewStats, TopTopicBrief

    @dataclass
    class _DummyProvider:
        def generate(self, req: LLMRequest):  # type: ignore[override]
            return type("Resp", (), {"text": "# 科技热点日报 · 2025-01-01\n\n(示例)"})()

    dummy_plan = ReportPlan(
        profile_name="TechDaily_CN",
        window_days=1,
        date_range_start=date(2025, 1, 1),
        date_range_end=date(2025, 1, 1),
        generated_at=datetime(2025, 1, 1),
        total_topics=1,
        total_articles=1,
        main_sources=["reuters.com"],
        topics=[TopicSectionPlan(topic_key="nvidia", display_name="英伟达", rank=1, score=1.2, article_count=1, source_count=1, articles=[ArticlePlan(id="1", title="示例标题", source_name="reuters.com", source_type="web")])],
        overview_stats=OverviewStats(total_sources=1, topic_scores_sum=1.2, sectors_breakdown={}, top_topics_brief=[TopTopicBrief(topic_key="nvidia", display_name="英伟达", score=1.2, article_count=1)]),
        appendix_items=[],
    )
    dummy_cfg = ReportConfig(profile_name="TechDaily_CN", window_days=1, timezone="UTC")
    out = generate_daily_report_markdown(dummy_plan, dummy_cfg, settings=None, llm_client=_DummyProvider())
    print(out.markdown)  # noqa: T201
