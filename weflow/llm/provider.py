from __future__ import annotations

"""
LLM Provider 抽象：
- 通过统一的请求/响应数据结构与协议（Protocol），屏蔽不同厂商 API 的差异。
- 便于未来替换为其他大模型服务（如 Azure OpenAI、阿里、百度等）。
"""

from dataclasses import dataclass
from typing import Protocol, Dict, Optional


@dataclass
class LLMRequest:
    """发给 LLM 的请求内容。"""
    system_prompt: str
    user_prompt: str
    temperature: float = 0.3
    max_tokens: int = 3000
    json_response: bool = False


@dataclass
class LLMResponse:
    """LLM 返回的主要文本与原始载荷（可选，用于调试）。"""
    text: str
    raw: Optional[Dict] = None


class LLMProvider(Protocol):
    """LLM 提供方协议：只要实现 generate 方法即可接入。"""
    def generate(self, req: LLMRequest) -> LLMResponse:
        ...
