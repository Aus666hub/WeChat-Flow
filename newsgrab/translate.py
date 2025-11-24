from __future__ import annotations

from typing import Optional
import os

from weflow.llm.openai_provider import OpenAIChatProvider
from weflow.llm.provider import LLMRequest


def _get_provider() -> Optional[OpenAIChatProvider]:
    try:
        from weflow.config import get_settings as _wf_settings
        s = _wf_settings()
        api_key = s.llm.openai_api_key or os.getenv("OPENAI_API_KEY")
        model = s.llm.openai_model or os.getenv("OPENAI_MODEL", "deepseek-chat")
        base = s.llm.openai_base_url or os.getenv("OPENAI_BASE_URL")
    except Exception:
        api_key = os.getenv("OPENAI_API_KEY")
        model = os.getenv("OPENAI_MODEL", "deepseek-chat")
        base = os.getenv("OPENAI_BASE_URL")
    if not api_key:
        return None
    if not base:
        os.environ.setdefault("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
    return OpenAIChatProvider(api_key=api_key, model=model)


def translate_title_to_zh(title: str) -> str:
    # if already contains CJK, return as is
    if any('\u4e00' <= ch <= '\u9fff' for ch in title):
        return title
    provider = _get_provider()
    if not provider:
        return title
    prompt = (
        "将下面的英文新闻标题翻译成简洁、准确的中文标题，保留通行译名（Nvidia→英伟达，TSMC→台积电），"
        "不超过25个字，只返回译文，不要任何解释或引号。\n标题：" + title
    )
    req = LLMRequest(system_prompt="你是严谨的中文新闻编辑。", user_prompt=prompt, temperature=0.2)
    try:
        out = provider.generate(req).text.strip()
        # 清理可能的引号与句号
        out = out.strip('"“”')
        return out or title
    except Exception:
        return title

