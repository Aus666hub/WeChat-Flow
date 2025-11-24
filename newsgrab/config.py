from __future__ import annotations

"""
Configuration loader for newsgrab.
- Reads environment variables via pydantic BaseSettings
- Allows optional YAML overrides (config.yaml)

RSS 配置说明（预留给未来的 RssSearchProvider）
- Settings 中新增 rss_feeds 字段：为 RSS 搜索模块提供按站点划分的 RSS 列表。
  - key 为站点域名（如 "reuters.com"、"www.ft.com"）
  - value 为该站点的一组 RSS/Feed 地址列表
- 加载优先级：
  1) YAML 中的 rss_feeds 作为基础配置；
  2) 环境变量 RSS_FEEDS_JSON（JSON 字符串）在其上进行覆盖/追加：同名站点覆盖，新增站点追加。
"""

from typing import Optional, List, Dict, Any, Tuple
try:
    from pydantic_settings import BaseSettings, SettingsConfigDict
except Exception:  # fallback for pydantic<2 envs
    from pydantic import BaseSettings  # type: ignore
    SettingsConfigDict = dict  # type: ignore
from pydantic import Field
import os
import yaml
import json
import logging

from .models import TopicEntity


class Settings(BaseSettings):
    # Firecrawl
    firecrawl_api_key: str = Field(env=["FIRECRAWL_API_KEY", "FIRECRAWL_KEY"])  # required
    firecrawl_base_url: str = Field(default="https://api.firecrawl.dev", env="FIRECRAWL_BASE_URL")

    # Notion
    notion_token: str = Field(env="NOTION_TOKEN")  # required
    notion_database_id: str = Field(env="NOTION_DATABASE_ID")  # required
    # Optional database for hotspot leaderboards (when writing hotspots back to Notion)
    notion_hotspots_database_id: Optional[str] = Field(default=None, env="NOTION_HOTSPOTS_DATABASE_ID")

    # Defaults & runtime
    default_sources: str = Field(default="bloomberg.com,reuters.com,ft.com", env="DEFAULT_SOURCES")
    default_keywords: str = Field(
        default="semiconductor HBM, compute GPU, AI consumer electronics, AI electric vehicle",
        env="DEFAULT_KEYWORDS",
    )

    # Concurrency/rate-limit
    max_concurrency: int = Field(default=4, env="MAX_CONCURRENCY")
    qps: float = Field(default=0.5, env="QPS")  # queries per second for scrape
    timeout: int = Field(default=30, env="TIMEOUT")  # per request timeout seconds

    # Retries
    retry_max: int = Field(default=3, env="RETRY_MAX")
    retry_backoff_base: float = Field(default=1.6, env="RETRY_BACKOFF_BASE")

    # Behavior
    save_screenshot: bool = Field(default=False, env="SAVE_SCREENSHOT")
    # Raw snapshots
    enable_raw_snapshot: bool = Field(default=False, env="ENABLE_RAW_SNAPSHOT")
    raw_snapshot_dir: str = Field(default="newsgrab/raw", env="RAW_SNAPSHOT_DIR")

    # 429 replay controls
    retry_429_delay_minutes: int = Field(default=20, env="RETRY_429_DELAY_MINUTES")
    retry_429_max_per_domain: int = Field(default=0, env="RETRY_429_MAX_PER_DOMAIN")  # 0 = unlimited
    retry_429_qps_factor: float = Field(default=0.5, env="RETRY_429_QPS_FACTOR")  # applied to domain/base qps

    # Notion defaults (configurable status/category)
    # Structure example:
    # notion_defaults:
    #   status: { field_candidates: ["状态", "Status"], value: "草稿", en_value: "Draft" }
    #   category: { field_candidates: ["分类", "栏目", "Section", "Category"], value: "新闻", en_value: "News" }
    notion_defaults: Dict[str, Any] = Field(default_factory=dict, env="NOTION_DEFAULTS")
    # Optional per-database overrides:
    # notion_databases:
    #   - id: "<db-id>"
    #     defaults:
    #       status: { value: "初筛", en_value: "Pre-Screen" }
    #       category: { value: "科技", en_value: "Tech" }
    notion_databases: List[Dict[str, Any]] = Field(default_factory=list, env="NOTION_DATABASES")

    # Outline enrich controls
    outline_batch_size: int = Field(default=20, env="OUTLINE_BATCH_SIZE")
    outline_retry_max: int = Field(default=2, env="OUTLINE_RETRY_MAX")

    # LLM / OpenAI-compatible provider
    openai_api_key: Optional[str] = Field(default=None, env="OPENAI_API_KEY")
    openai_model: str = Field(default="deepseek-chat", env="OPENAI_MODEL")
    openai_base_url: Optional[str] = Field(default=None, env="OPENAI_BASE_URL")

    # Schedule behavior
    schedule_metadata_only: bool = Field(default=True, env="SCHEDULE_METADATA_ONLY")
    schedule_since_days: int = Field(default=7, env="SCHEDULE_SINCE_DAYS")
    # Optional hard cap for schedule to avoid ancient articles
    max_article_age_days_for_schedule: Optional[int] = Field(default=None, env="MAX_ARTICLE_AGE_DAYS_FOR_SCHEDULE")

    # Topic entities (hotspot) configuration
    topics_config_path: str = Field(default="newsgrab/topics.yaml", env="TOPICS_CONFIG_PATH")
    topic_entities: List[TopicEntity] = Field(default_factory=list)
    topic_watchlists: Dict[str, List[str]] = Field(default_factory=dict)

    # Source weights for hotspot scoring (per source_name)
    source_weights: Dict[str, float] = Field(default_factory=dict)
    source_weight_default: float = Field(default=1.0)

    # RSS 源配置：按站点域名划分的 RSS/Feed 列表
    # 例如：{"reuters.com": ["https://www.reuters.com/markets/rssFeed"]}
    rss_feeds: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="按站点域名划分的 RSS 源配置，例如 {'reuters.com': ['https://www.reuters.com/markets/rssFeed']}",
    )
    # 拉取 RSS 时使用的请求超时时间（秒）
    rss_timeout: float = Field(default=10.0, description="读取 RSS 源时的 HTTP 请求超时时间（秒）", env="RSS_TIMEOUT")

    # pydantic v2 settings
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)  # type: ignore


def load_settings(config_path: Optional[str] = None) -> Settings:
    """Load Settings, optionally overlaying config.yaml values."""
    s = Settings()  # env first
    # YAML overrides
    path = config_path or os.getenv("NEWSGRAB_CONFIG")
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        # supported overrides
        for k in (
            "default_sources",
            "default_keywords",
            "max_concurrency",
            "qps",
            "timeout",
            "retry_max",
            "retry_backoff_base",
            "save_screenshot",
            "enable_raw_snapshot",
            "raw_snapshot_dir",
            "retry_429_delay_minutes",
            "retry_429_max_per_domain",
            "retry_429_qps_factor",
            "notion_hotspots_database_id",
            "notion_defaults",
            "notion_databases",
            "outline_batch_size",
            "outline_retry_max",
            "openai_api_key",
            "openai_model",
            "openai_base_url",
            "schedule_metadata_only",
            "schedule_since_days",
            "max_article_age_days_for_schedule",
            "topics_config_path",
            "source_weights",
            "source_weight_default",
            # YAML 中的 RSS 源配置：作为基础配置，后续可被 RSS_FEEDS_JSON 覆盖/追加
            "rss_feeds",
            "rss_timeout",
        ):
            if k in data:
                setattr(s, k, data[k])
    # Load topic entities/watchlists from YAML + optional env JSON overlays
    try:
        ents, wl = load_topic_entities_from_yaml(s.topics_config_path)
        # Env JSON overlays
        ents_json = os.getenv("TOPIC_ENTITIES_JSON")
        if ents_json:
            try:
                payload = json.loads(ents_json)
                if isinstance(payload, list):
                    ents = _merge_topic_entities(ents, payload)
                else:
                    logging.warning("TOPIC_ENTITIES_JSON is not a list; ignored")
            except Exception as e:
                logging.warning("Failed to parse TOPIC_ENTITIES_JSON: %s", e)
        w_json = os.getenv("TOPIC_WATCHLISTS_JSON")
        if w_json:
            try:
                payload = json.loads(w_json)
                if isinstance(payload, dict):
                    wl.update({str(k): list(v) for k, v in payload.items() if isinstance(v, list)})
                else:
                    logging.warning("TOPIC_WATCHLISTS_JSON is not an object; ignored")
            except Exception as e:
                logging.warning("Failed to parse TOPIC_WATCHLISTS_JSON: %s", e)
        s.topic_entities = ents
        s.topic_watchlists = wl
    except Exception as e:
        # Never break settings loading due to topics; just warn
        logging.warning("topics loading failed: %s", e)
    # Optional env JSON for source_weights
    try:
        sw_json = os.getenv("SOURCE_WEIGHTS_JSON")
        if sw_json:
            payload = json.loads(sw_json)
            if isinstance(payload, dict):
                # normalize to float
                for k, v in payload.items():
                    try:
                        s.source_weights[str(k)] = float(v)
                    except Exception:
                        pass
            else:
                logging.warning("SOURCE_WEIGHTS_JSON is not an object; ignored")
    except Exception as e:
        logging.warning("Failed to parse SOURCE_WEIGHTS_JSON: %s", e)

    # Env JSON overlay for rss_feeds（使用环境变量对 RSS 源进行覆盖/追加）
    # 设计目的：便于在不同部署环境中，通过环境变量快速调整或追加 RSS 源，
    # 而无需修改 YAML 文件。覆盖策略为：同名站点覆盖，新站点追加。
    try:
        rf_json = os.getenv("RSS_FEEDS_JSON")
        if rf_json:
            try:
                payload = json.loads(rf_json)
                if isinstance(payload, dict):
                    s.rss_feeds = _merge_rss_feeds(s.rss_feeds, payload)
                else:
                    logging.warning("RSS_FEEDS_JSON 不是对象类型（应为 {site: [feeds]}）；已忽略")
            except Exception as e:
                logging.warning("解析 RSS_FEEDS_JSON 失败：%s", e)
    except Exception as e:
        logging.warning("读取 RSS_FEEDS_JSON 失败：%s", e)
    return s


def load_topic_entities_from_yaml(path: str) -> Tuple[List[TopicEntity], Dict[str, List[str]]]:
    """Load topic entities and watchlists from a YAML file.

    Returns (entities, watchlists). On any error, returns ([], {}) and logs a warning.
    """
    ents: List[TopicEntity] = []
    watchlists: Dict[str, List[str]] = {}
    if not path or not os.path.exists(path):
        logging.warning("topics.yaml not found at %s", path)
        return ents, watchlists
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        for it in (data.get("topics") or []):
            if not isinstance(it, dict):
                continue
            try:
                ents.append(TopicEntity(**it))
            except Exception as e:
                logging.warning("invalid topic entity skipped: %s", e)
        wl = data.get("watchlists") or {}
        if isinstance(wl, dict):
            for k, v in wl.items():
                if isinstance(v, list):
                    watchlists[str(k)] = [str(x) for x in v]
        return ents, watchlists
    except Exception as e:
        logging.warning("failed to load topics.yaml %s: %s", path, e)
        return [], {}


def _merge_topic_entities(base: List[TopicEntity], overlay: List[Dict[str, Any]]) -> List[TopicEntity]:
    """Merge topic entities by key: overlay entries update or append to base.

    - base: existing TopicEntity list
    - overlay: list of dict-like entities from JSON
    Returns a new list.
    """
    by_key: Dict[str, TopicEntity] = {e.key: e for e in base}
    for raw in overlay:
        try:
            key = str(raw.get("key")) if isinstance(raw, dict) and raw.get("key") is not None else None
            if not key:
                continue
            if key in by_key:
                # deep-merge fields
                existing = by_key[key]
                merged = _merge_entity_dict(_model_to_dict(existing), raw)
                try:
                    by_key[key] = TopicEntity(**merged)
                except Exception:
                    # fallback to existing if merged invalid
                    logging.warning("merged topic invalid for key=%s; keep existing", key)
            else:
                by_key[key] = TopicEntity(**raw)
        except Exception as e:
            logging.warning("invalid overlay topic skipped: %s", e)
    return list(by_key.values())


def _model_to_dict(m: Any) -> Dict[str, Any]:
    try:
        return m.model_dump()  # pydantic v2
    except Exception:
        try:
            return m.dict()  # pydantic v1
        except Exception:
            return {}


def _merge_entity_dict(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_entity_dict(out[k], v)
        else:
            out[k] = v
    return out


def _merge_rss_feeds(base: Dict[str, List[str]], overlay: Dict[str, Any]) -> Dict[str, List[str]]:
    """合并 RSS 源配置：同名站点覆盖，新站点追加。

    - base: 现有 RSS 配置（通常来自 YAML）
    - overlay: 来自环境变量 RSS_FEEDS_JSON 的覆盖对象
      格式示例：{"reuters.com": ["https://..."], "www.ft.com": ["https://..."]}

    返回合并后的新字典；列表内元素会进行去重与字符串化，保持简洁。
    """
    out: Dict[str, List[str]] = {str(k): list(v) for k, v in (base or {}).items() if isinstance(v, list)}
    for site, feeds in (overlay or {}).items():
        try:
            site_key = str(site)
            if isinstance(feeds, list):
                # 只保留字符串类型的 feed URL，并去重
                cleaned = []
                for f in feeds:
                    try:
                        s = str(f).strip()
                        if s and s not in cleaned:
                            cleaned.append(s)
                    except Exception:
                        continue
                out[site_key] = cleaned
        except Exception:
            continue
    return out


# Optional cached accessor for transitional use
_CACHED_SETTINGS: Optional[Settings] = None


def get_settings(config_path: Optional[str] = None) -> Settings:
    global _CACHED_SETTINGS
    if _CACHED_SETTINGS is None:
        _CACHED_SETTINGS = load_settings(config_path)
    return _CACHED_SETTINGS
