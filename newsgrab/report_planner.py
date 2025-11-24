from __future__ import annotations

"""
Rule-based planner to convert HotspotResult + ContentItemLite into a ReportPlan.

Pure in-memory transformation:
- no network/LLM/Notion/Firecrawl calls
- no side effects beyond returning a ReportPlan
"""

from typing import Dict, List, Optional
from datetime import datetime, date, timedelta
from collections import Counter

from .report_models import (
    ReportConfig,
    ReportPlan,
    TopicSectionPlan,
    ArticlePlan,
    OverviewStats,
    TopTopicBrief,
    AppendixItem,
)
from .hotspots import HotspotResult, HotTopic, ContentItemLite


# number of main sources to keep in ReportPlan.main_sources
MAIN_SOURCES_TOP_N = 5


def _time_key(dt: Optional[datetime]) -> float:
    """Convert datetime to sortable key; None is treated as oldest (0.0)."""
    try:
        return dt.timestamp() if isinstance(dt, datetime) else 0.0
    except Exception:
        return 0.0


def _select_topics(
    topics: List[HotTopic],
    *,
    min_articles: int,
    top_k: int,
) -> List[HotTopic]:
    """Filter and sort topics per planner rules, return top-K.

    Sorting: score desc, latest_time desc, topic_key asc.
    Fallback: if strict filter yields empty, try >=1 articles.
    """
    # strict filter
    filtered = [t for t in topics if int(getattr(t, "article_count", 0)) >= int(min_articles)]
    if not filtered:
        filtered = [t for t in topics if int(getattr(t, "article_count", 0)) >= 1]
    if not filtered:
        return []

    filtered.sort(
        key=lambda t: (
            float(getattr(t, "score", 0.0) or 0.0),
            _time_key(getattr(t, "latest_time", None)),
            str(getattr(t, "topic_key", "")),
        ),
        reverse=False,
    )
    # We sorted ascending by the tuple above for last key asc; flip for score/latest desc by composing
    # Instead, explicitly sort in two passes for clarity.
    filtered.sort(key=lambda t: str(getattr(t, "topic_key", "")))
    filtered.sort(key=lambda t: _time_key(getattr(t, "latest_time", None)), reverse=True)
    filtered.sort(key=lambda t: float(getattr(t, "score", 0.0) or 0.0), reverse=True)
    return filtered[: max(0, int(top_k))]


def _compute_importance(it: ContentItemLite, window_days: int, now: datetime) -> float:
    """Compute importance score = source_priority * recency_factor.

    recency_factor in [0.5, 1.0] within the window; publish_time None -> 1.0.
    If window_days <= 0, treat as 1.0 to avoid division by zero.
    """
    try:
        sp = float(getattr(it, "source_priority", 1.0) or 1.0)
    except Exception:
        sp = 1.0
    if not isinstance(getattr(it, "publish_time", None), datetime):
        return max(0.0, sp * 1.0)
    if window_days <= 0:
        return max(0.0, sp * 1.0)
    try:
        delta_days = (now.date() - it.publish_time.date()).days  # type: ignore[attr-defined]
    except Exception:
        delta_days = 0
    recency = 1.0 - (float(delta_days) / float(max(1, int(window_days))))
    recency = max(0.5, recency)
    return max(0.0, sp * recency)


def _build_article_plans_for_topic(
    topic: HotTopic,
    *,
    items_by_id: Dict[str, ContentItemLite],
    window_days: int,
    now: datetime,
    max_per_topic: int,
) -> List[ArticlePlan]:
    """Create sorted representative ArticlePlan list for a topic.

    - keep original item_ids sequence for traversal
    - compute importance_score for each mapped article
    - sort by importance_score desc and truncate to max_per_topic
    """
    plans: List[ArticlePlan] = []
    item_ids: List[str] = list(getattr(topic, "item_ids", []) or [])
    for iid in item_ids:
        it = items_by_id.get(iid)
        if not it:
            continue
        score = _compute_importance(it, window_days, now)
        # url may not exist on ContentItemLite; fetch via getattr
        url = getattr(it, "url", None)
        plans.append(
            ArticlePlan(
                id=it.id,
                title=it.title,
                source_name=it.source_name,
                source_type=it.source_type,
                url=url,
                publish_time=it.publish_time,
                fetch_time=it.fetch_time,
                summary=it.summary,
                tags=list(getattr(it, "tags", []) or []),
                importance_score=score,
            )
        )
    # sort and truncate
    plans.sort(key=lambda p: float(getattr(p, "importance_score", 0.0) or 0.0), reverse=True)
    return plans[: max(0, int(max_per_topic))]


def build_report_plan(
    config: ReportConfig,
    hotspot_result: HotspotResult,
    items_by_id: Dict[str, ContentItemLite],
    now: Optional[datetime] = None,
) -> ReportPlan:
    """Create a ReportPlan from hotspot analysis and content items.

    No I/O, pure rule-based selection.
    """
    now = now or datetime.utcnow()
    end_date: date = now.date()
    start_date: date = end_date - timedelta(days=max(0, int(config.window_days) - 1))

    topics_input: List[HotTopic] = list(getattr(hotspot_result, "topics", []) or [])
    if not topics_input:
        return ReportPlan(
            profile_name=config.profile_name,
            window_days=config.window_days,
            date_range_start=start_date,
            date_range_end=end_date,
            generated_at=now,
            total_topics=0,
            total_articles=0,
            main_sources=[],
            topics=[],
            overview_stats=None,
            appendix_items=[],
        )

    # Step 1: select topics
    selected: List[HotTopic] = _select_topics(
        topics_input,
        min_articles=int(config.min_articles_per_topic),
        top_k=int(config.top_k_topics),
    )
    if not selected:
        # no topics after filtering -> empty plan
        return ReportPlan(
            profile_name=config.profile_name,
            window_days=config.window_days,
            date_range_start=start_date,
            date_range_end=end_date,
            generated_at=now,
            total_topics=0,
            total_articles=0,
            main_sources=[],
            topics=[],
            overview_stats=None,
            appendix_items=[],
        )

    # rank topics (1-based)
    ranked = list(enumerate(selected, start=1))

    # Step 2 & 3: per topic select representative articles and build TopicSectionPlan
    topic_plans: List[TopicSectionPlan] = []
    for rank, t in ranked:
        articles = _build_article_plans_for_topic(
            t,
            items_by_id=items_by_id,
            window_days=int(config.window_days),
            now=now,
            max_per_topic=int(config.max_articles_per_topic),
        )

        topic_type = None
        sectors: List[str] = []
        try:
            meta = getattr(t, "meta", {}) or {}
            topic_type = meta.get("topic_type")
            if isinstance(meta.get("sectors"), list):
                sectors = [str(x) for x in meta.get("sectors") if isinstance(x, str)]
        except Exception:
            pass

        plan = TopicSectionPlan(
            topic_key=t.topic_key,
            display_name=t.display_name,
            rank=int(rank),
            score=float(getattr(t, "score", 0.0) or 0.0),
            article_count=len(articles),
            source_count=int(getattr(t, "source_count", 0) or 0),
            topic_type=topic_type,
            sectors=sectors,
            earliest_time=getattr(t, "earliest_time", None),
            latest_time=getattr(t, "latest_time", None),
            articles=articles,
            heuristic_title_hint=t.display_name,
            heuristic_key_points=[],
        )
        topic_plans.append(plan)

    # Step 4: overview stats
    if topic_plans:
        # total unique sources across all selected articles
        src_set = {a.source_name for tp in topic_plans for a in tp.articles if a.source_name}
        topic_scores_sum = float(sum(tp.score for tp in topic_plans))
        # sectors breakdown by topic occurrence
        sb: Dict[str, int] = {}
        for tp in topic_plans:
            for s in tp.sectors:
                sb[s] = sb.get(s, 0) + 1
        # top topics brief by rank
        topic_plans_sorted = sorted(topic_plans, key=lambda x: int(x.rank))
        briefs: List[TopTopicBrief] = [
            TopTopicBrief(
                topic_key=tp.topic_key,
                display_name=tp.display_name,
                score=tp.score,
                article_count=tp.article_count,
                sectors=list(tp.sectors or []),
            )
            for tp in topic_plans_sorted
        ]
        overview = OverviewStats(
            total_sources=len(src_set),
            topic_scores_sum=topic_scores_sum,
            sectors_breakdown=sb,
            top_topics_brief=briefs,
        )
    else:
        overview = None

    # Step 5: appendix items
    appendix_items: List[AppendixItem] = []
    if bool(getattr(config, "include_appendix", True)):
        for tp in topic_plans:
            for a in tp.articles:
                appendix_items.append(
                    AppendixItem(
                        topic_key=tp.topic_key,
                        topic_display_name=tp.display_name,
                        article_id=a.id,
                        title=a.title,
                        source_name=a.source_name,
                        publish_time=a.publish_time,
                        url=a.url,
                    )
                )

    # Step 6: summarize overall plan
    total_topics = len(topic_plans)
    total_articles = sum(len(tp.articles) for tp in topic_plans)
    # main sources: top-N by frequency across all selected articles
    c = Counter([a.source_name for tp in topic_plans for a in tp.articles if a.source_name])
    # tie-breaker: name asc
    main_sources = [k for k, _ in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[:MAIN_SOURCES_TOP_N]]

    plan = ReportPlan(
        profile_name=config.profile_name,
        window_days=config.window_days,
        date_range_start=start_date,
        date_range_end=end_date,
        generated_at=now,
        total_topics=total_topics,
        total_articles=total_articles,
        main_sources=main_sources,
        topics=topic_plans,
        overview_stats=overview,
        appendix_items=appendix_items,
    )
    return plan


if __name__ == "__main__":
    # Minimal self-check (no side effects on import)
    from .report_models import ReportConfig

    cfg = ReportConfig(profile_name="TechDaily_CN", window_days=1, timezone="UTC")
    empty_result = HotspotResult(window_days=1, generated_at=datetime.utcnow(), topics=[])
    plan = build_report_plan(cfg, empty_result, items_by_id={})
    print(plan.model_dump())  # noqa: T201

