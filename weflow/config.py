"""
配置模块：
- 负责从环境变量中读取项目所需的配置（LLM、微信、Notion、应用级别）。
- 使用 dataclass 将配置结构化，便于在代码中类型安全地引用。
"""

import os
from dataclasses import dataclass, field
from typing import Optional

try:
    # Optional: load .env for local dev
    from dotenv import load_dotenv  # type: ignore

    load_dotenv()  # silently no-op if not present
except Exception:
    pass


@dataclass
class LLMSettings:
    """大模型（LLM）相关配置。"""
    provider: str = os.getenv("LLM_PROVIDER", "openai").lower()
    openai_api_key: Optional[str] = os.getenv("OPENAI_API_KEY")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    # 可选：自定义 OpenAI 兼容 API 的 Base URL（例如 DeepSeek: https://api.deepseek.com/v1）
    openai_base_url: Optional[str] = os.getenv("OPENAI_BASE_URL")


@dataclass
class WeChatSettings:
    """微信公众号相关配置（仅草稿/素材/图片接口）。"""
    appid: str = os.getenv("WECHAT_APPID", "")
    appsecret: str = os.getenv("WECHAT_APPSECRET", "")
    api_base: str = os.getenv("WECHAT_API_BASE", "https://api.weixin.qq.com")


@dataclass
class NotionSettings:
    """Notion API 相关配置。"""
    token: str = os.getenv("NOTION_TOKEN", "")
    database_id: str = os.getenv("NOTION_DATABASE_ID", "")


@dataclass
class AppSettings:
    """应用级配置（环境、日志等级等）。"""
    env: str = os.getenv("APP_ENV", "dev")
    log_level: str = os.getenv("LOG_LEVEL", "INFO")


@dataclass
class NewsSettings:
    """外部新闻检索相关配置（NewsAPI/Bing等）。"""
    newsapi_key: str = os.getenv("NEWSAPI_KEY", os.getenv("NEWS_API_KEY", ""))
    default_language: str = os.getenv("NEWS_LANGUAGE", "zh,en")  # 逗号分隔，供上层选择


@dataclass
class Settings:
    """聚合所有配置项。使用 default_factory 避免可变默认值问题。"""
    app: AppSettings = field(default_factory=AppSettings)
    llm: LLMSettings = field(default_factory=LLMSettings)
    wechat: WeChatSettings = field(default_factory=WeChatSettings)
    notion: NotionSettings = field(default_factory=NotionSettings)
    news: NewsSettings = field(default_factory=NewsSettings)


def get_settings() -> Settings:
    """返回 Settings 实例，供其他模块调用。"""
    return Settings()
