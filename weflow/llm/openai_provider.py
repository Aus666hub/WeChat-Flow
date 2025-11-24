"""
OpenAI 提供方实现：
- 使用 Chat Completions API 调用大模型，支持 system + user 消息。
- 支持通过环境变量覆盖 base_url 以兼容代理或私有化网关。
"""

import os
from typing import Dict

import requests

from .provider import LLMProvider, LLMRequest, LLMResponse


class OpenAIChatProvider(LLMProvider):
    def __init__(self, api_key: str, model: str = "gpt-4o-mini") -> None:
        # 保存 API Key 与模型名
        self.api_key = api_key
        self.model = model
        # 允许通过环境变量覆盖 API Base（支持 Azure/代理等场景）
        self.base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        # 使用 requests 会话；默认不信任系统代理（避免公司/环境代理导致连不通）
        self.session = requests.Session()
        trust_env = os.getenv("OPENAI_TRUST_ENV", "false").lower() not in ("false", "0", "no", "off")
        self.session.trust_env = trust_env
        # 请求超时时间（秒）
        try:
            self.timeout = int(os.getenv("OPENAI_TIMEOUT", "60"))
        except Exception:
            self.timeout = 60

    def generate(self, req: LLMRequest) -> LLMResponse:
        """调用 OpenAI 的 chat/completions 接口完成一次对话生成。"""
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        # 组装对话消息：system + user
        messages = [
            {"role": "system", "content": req.system_prompt},
            {"role": "user", "content": req.user_prompt},
        ]
        # 请求体，包括温度与可选的 JSON 响应格式
        data: Dict = {
            "model": self.model,
            "messages": messages,
            "temperature": req.temperature,
        }
        if req.json_response:
            data["response_format"] = {"type": "json_object"}

        # 发起 HTTP 请求
        resp = self.session.post(url, headers=headers, json=data, timeout=self.timeout)
        resp.raise_for_status()
        payload = resp.json()
        # 提取生成的文本
        text = payload.get("choices", [{}])[0].get("message", {}).get("content", "")
        return LLMResponse(text=text, raw=payload)
