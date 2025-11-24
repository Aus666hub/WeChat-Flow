from __future__ import annotations

from typing import Optional, List, Dict
from pydantic import BaseModel, Field


class SearchResult(BaseModel):
    source: str
    url: str
    title: str
    published_at: Optional[str] = None
    snippet: Optional[str] = None


class PageDoc(BaseModel):
    url: str
    domain: str
    status: int
    title: Optional[str] = None
    markdown: Optional[str] = None
    html_text: Optional[str] = None
    summary: Optional[str] = None
    published_at: Optional[str] = None
    section: Optional[str] = None
    authors: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    screenshot_url: Optional[str] = None
    paywall: bool = False


class NotionItem(BaseModel):
    title: str
    source: str
    url: str
    publish_time: Optional[str]
    section: Optional[str]
    tags: List[str] = Field(default_factory=list)
    summary: Optional[str]
    full_text: Optional[str]
    paywall: bool = False
    screenshot_url: Optional[str] = None
    hash: str


class RunStats(BaseModel):
    total_candidates: int = 0
    deduped: int = 0
    scraped_ok: int = 0
    paywalled: int = 0
    notion_upserted: int = 0
    failed: int = 0
    by_error: Dict[str, int] = Field(default_factory=dict)
    created: List[Dict[str, str]] = Field(default_factory=list)
    # URLs that failed due to HTTP 429 and are suitable for replay
    retry_429: List[str] = Field(default_factory=list)


class EnrichReport(BaseModel):
    total: int = 0
    success: int = 0
    failed: int = 0
    skipped: int = 0
    details: List[Dict[str, str]] = Field(default_factory=list)


class TopicEntity(BaseModel):
    """Topic entity definition used by forthcoming hotspot analysis.

    - key: canonical topic id (e.g., "nvidia")
    - labels: human-friendly labels per locale (zh/en)
    - aliases: list of alternative surface forms to match
    - type: semantic class (company/product/theme/person/index...)
    - sectors: tags for grouping (e.g., semiconductor, ai)
    - priority: relative importance for ranking
    - enabled: whether this topic is active
    - match/weights/sources: nested configs for matching behavior and scoping
    """

    key: str
    labels: Dict[str, str] = Field(default_factory=dict)
    aliases: List[str] = Field(default_factory=list)
    type: str = "theme"
    sectors: List[str] = Field(default_factory=list)
    priority: int = 0
    enabled: bool = True

    class MatchConfig(BaseModel):
        mode: str = "substring"  # substring / word / regex
        case_sensitive: bool = False

    match: MatchConfig = Field(default_factory=MatchConfig)

    class WeightsConfig(BaseModel):
        type_weight: float = 1.0

    weights: WeightsConfig = Field(default_factory=WeightsConfig)

    class SourcesConfig(BaseModel):
        include: List[str] = Field(default_factory=list)
        exclude: List[str] = Field(default_factory=list)

    sources: SourcesConfig = Field(default_factory=SourcesConfig)
