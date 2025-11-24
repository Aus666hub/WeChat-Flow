from __future__ import annotations

"""
Report data models for "热点日报" (hot news daily/weekly).

This module defines planner/writer-facing structures only. No runtime logic
or external calls are included. Keep it import-safe for other modules.
"""

from typing import List, Dict, Optional
from datetime import datetime, date

from pydantic import BaseModel, Field


class ReportConfig(BaseModel):
    """Configuration for generating a daily/weekly report.

    Typically constructed by CLI/config.yaml and passed into planner/writer.
    """

    # 配置名称，例如 "TechDaily_CN"
    profile_name: str

    # 时间窗口天数：日报通常=1，周报可为7
    window_days: int

    # 时区字符串，例如 "Asia/Shanghai"
    timezone: str

    # 选题范围：watchlists 对应 topics.yaml 中的 watchlist key
    watchlists: List[str] = Field(default_factory=list)

    # 限定来源：域名或公众号名列表，None 或空列表表示不做限定
    sources: Optional[List[str]] = None

    # 选题策略：最多写几个话题
    top_k_topics: int = 3

    # 选题策略：一个话题至少需要多少篇文章才会被写入
    min_articles_per_topic: int = 2

    # 每个话题最多展示多少篇“代表资讯”
    max_articles_per_topic: int = 3

    # 写作风格 key，例如 "newsletter_cn"
    style: str = "newsletter_cn"

    # 是否生成“附录：代表资讯列表”
    include_appendix: bool = True

    # 输出格式，目前可以只支持 "markdown"
    output_format: str = "markdown"


class ArticlePlan(BaseModel):
    """Representative article plan under a topic section.

    Derived from ContentItemLite or Notion page fields.
    """

    # 原始内容的唯一标识，例如 Notion page id
    id: str

    # 文章标题
    title: str

    # 来源名称：域名或公众号名
    source_name: str

    # 来源类型，例如 "web" / "wechat"
    source_type: str

    # 原文链接（如果有）
    url: Optional[str] = None

    # 发布时间（如果解析到）
    publish_time: Optional[datetime] = None

    # 抓取/入库时间（对应 fetch_time）
    fetch_time: Optional[datetime] = None

    # 简短摘要或大纲
    summary: Optional[str] = None

    # 标签/栏目信息
    tags: List[str] = Field(default_factory=list)

    # 内部使用的权重评分
    importance_score: float = 0.0


class TopicSectionPlan(BaseModel):
    """One topic section for the report body (e.g., NVIDIA / TSMC)."""

    # 话题 key，对应 topics.yaml 中的 key
    topic_key: str

    # 用于展示的中文/英文名称
    display_name: str

    # 在本次日报中的排序名次，从 1 开始
    rank: int

    # 热度得分，来自 HotTopic.score
    score: float

    # 为本话题选中的文章数量
    article_count: int

    # 涉及的来源数量
    source_count: int

    # 话题类型，例如 "company" / "product" / "theme"
    topic_type: Optional[str] = None

    # 行业/主题标签
    sectors: List[str] = Field(default_factory=list)

    # 窗口内最早/最新相关报道时间
    earliest_time: Optional[datetime] = None
    latest_time: Optional[datetime] = None

    # 选入的代表资讯列表
    articles: List[ArticlePlan] = Field(default_factory=list)

    # 给 Writer 的“一句话小标题提示”
    heuristic_title_hint: Optional[str] = None

    # 给 Writer 的要点提示（关键词/短语）
    heuristic_key_points: List[str] = Field(default_factory=list)


class TopTopicBrief(BaseModel):
    """Brief record for top topics in the overview section."""

    # 话题 key 和展示名称
    topic_key: str
    display_name: str

    # 热度得分和文章数
    score: float
    article_count: int

    # 所属 sector 列表
    sectors: List[str] = Field(default_factory=list)


class OverviewStats(BaseModel):
    """Aggregated stats for overview/summary paragraphs."""

    # 报告中出现的来源总数
    total_sources: int

    # 所有选入话题的得分总和
    topic_scores_sum: float

    # 各 sector 对应的话题数量
    sectors_breakdown: Dict[str, int] = Field(default_factory=dict)

    # 按 rank 顺序列出的“简要话题列表”
    top_topics_brief: List[TopTopicBrief] = Field(default_factory=list)


class AppendixItem(BaseModel):
    """Appendix item entry grouped by topic."""

    topic_key: str
    topic_display_name: str

    article_id: str
    title: str
    source_name: str

    publish_time: Optional[datetime] = None
    url: Optional[str] = None


class ReportPlan(BaseModel):
    """Planner output consumed by the writer to produce final draft."""

    # 配置名 / 报告 profile
    profile_name: str

    # 时间窗口与日期范围
    window_days: int
    date_range_start: date
    date_range_end: date

    # 报告生成时间
    generated_at: datetime

    # 选入写稿的话题总数
    total_topics: int

    # 这些话题下选入的代表资讯总数
    total_articles: int

    # 本次报告涉及的主要来源（去重后 Top N）
    main_sources: List[str] = Field(default_factory=list)

    # 报告正文要写的各个话题小节
    topics: List[TopicSectionPlan] = Field(default_factory=list)

    # 用于概览/小结的统计数据
    overview_stats: Optional[OverviewStats] = None

    # 附录中的资讯条目（include_appendix 为 True 时使用）
    appendix_items: List[AppendixItem] = Field(default_factory=list)


class ReportSection(BaseModel):
    """One markdown section in the final report output."""

    # 小节标题
    title: str

    # 该小节对应的 Markdown 内容
    body_markdown: str

    # 若该小节对应某个话题，则关联 topic_key，否则为 None
    topic_key: Optional[str] = None


class ReportDraft(BaseModel):
    """Writer output: complete markdown + optional structured sections."""

    # 报告元信息
    profile_name: str
    window_days: int
    date_range_start: date
    date_range_end: date
    generated_at: datetime

    # 完整的 Markdown 文本
    markdown: str

    # 可选：拆分的段落列表
    sections: List[ReportSection] = Field(default_factory=list)


if __name__ == "__main__":
    # Minimal smoke test to ensure model construction works (does not run on import)
    rp = ReportPlan(
        profile_name="TechDaily_CN",
        window_days=1,
        date_range_start=date.today(),
        date_range_end=date.today(),
        generated_at=datetime.utcnow(),
        total_topics=0,
        total_articles=0,
    )
    print(rp.model_dump())  # noqa: T201

