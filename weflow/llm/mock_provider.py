from __future__ import annotations

"""
Mock LLM 提供方：
- 用于本地/离线测试，不需要外部网络或真实大模型。
- 根据不同阶段的提示词返回可预测的示例文本，保证流程能跑通。
"""

from .provider import LLMProvider, LLMRequest, LLMResponse


class MockLLMProvider(LLMProvider):
    def generate(self, req: LLMRequest) -> LLMResponse:
        up = (req.user_prompt or "").lower()
        if "文章大纲" in req.user_prompt or "大纲" in req.user_prompt:
            text = (
                "导语：这是一段用于测试的导语。\n\n"
                "## 背景\n- 要点A\n- 要点B\n\n"
                "## 现状\n- 要点C\n- 要点D\n\n"
                "## 趋势\n- 要点E\n- 要点F\n"
            )
            return LLMResponse(text=text)
        if "撰写一篇公众号长文" in req.user_prompt or "Markdown结构" in req.user_prompt:
            text = (
                "## 背景\n这是一个测试段落，用于验证生成与同步流程。\n\n"
                "## 正文要点\n- 要点1\n- 要点2\n- 要点3\n\n"
                "## 结尾\n约200字结尾（示例）。这是一个简化的结尾段落。\n\n"
                "## 参考文献\n- [来源1] 测试链接 https://example.com\n"
            )
            return LLMResponse(text=text)
        if "摘要" in req.user_prompt or "标题候选" in req.user_prompt:
            text = (
                "这是一段50-80字的摘要，用于测试。\n"
                "- 测试标题候选一\n- 测试标题候选二\n- 测试标题候选三\n"
            )
            return LLMResponse(text=text)
        if "小红书" in req.user_prompt:
            return LLMResponse(text="小红书风格文案示例✨ 要点A、要点B、要点C。欢迎收藏与交流！")
        if "微博" in req.user_prompt:
            return LLMResponse(text="微博文案示例：信息密度高 #测试 #示例")
        return LLMResponse(text="测试返回文本。")

