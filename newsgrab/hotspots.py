from __future__ import annotations

"""
HotspotEngine (core, in-memory only)

This module implements a minimal, pure-logic hotspot analysis pipeline that does not
touch external systems (Notion/Firecrawl/CLI). It relies solely on:
- Settings (newsgrab.config.Settings) for topic_entities/topic_watchlists
- TopicEntity (newsgrab.models.TopicEntity) for entity definitions

The pipeline:
1) build_topic_units:  ContentItemLite + TopicEntity -> TopicUnit list
2) aggregate_topics:   TopicUnit list -> topic_key -> HotTopic (with score)
3) select_hot_topics:  filtering + sorting to produce top-K
4) analyze_hotspots:   convenience entrypoint that ties everything together

Scoring v0.1 (simple & explainable):
  weight = 1.0 * source_priority * type_weight * recency_decay
  where recency_decay = max(0, 1 - delta_days / since_days)
        (publish_time None -> 1.0)

Matching v0.1:
- Supported modes: substring / word / regex (default substring)
- Case sensitivity controlled by TopicEntity.match.case_sensitive (default False)
"""

from datetime import datetime
from typing import List, Optional, Iterable, Dict, Tuple, Sequence
import logging
import re

from pydantic import BaseModel, Field

from .config import Settings
from .models import TopicEntity


logger = logging.getLogger(__name__)


class ContentItemLite(BaseModel):
    id: str
    source_type: str  # "web" / "wechat" / ...
    source_name: str  # e.g. "reuters.com" / "www.ft.com"
    source_priority: float = 1.0
    title: str
    summary: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    publish_time: Optional[datetime] = None
    fetch_time: Optional[datetime] = None


class TopicUnit(BaseModel):
    topic_key: str
    item_id: str
    source_name: str
    source_type: str
    source_priority: float
    publish_time: Optional[datetime]
    topic_type: str
    type_weight: float


class HotTopic(BaseModel):
    topic_key: str
    display_name: str
    score: float
    article_count: int
    source_count: int
    latest_time: Optional[datetime]
    earliest_time: Optional[datetime]
    item_ids: List[str]
    meta: dict = Field(default_factory=dict)


class HotspotResult(BaseModel):
    window_days: int
    generated_at: datetime
    topics: List[HotTopic]


_TYPE_PRIORITY = {
    "company": 3,
    "product": 2,
    "theme": 1,
}

_DEFAULT_TYPE_WEIGHT = {
    "company": 1.2,
    "product": 1.1,
    "theme": 1.0,
}


def _norm_text(s: Optional[str], lower: bool) -> str:
    if not s:
        return ""
    return s.lower() if lower else s


def _match_alias(alias: str, text: str, mode: str, case_sensitive: bool) -> bool:
    if not alias:
        return False
    if not text:
        return False
    if mode == "regex":
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            return re.search(alias, text, flags) is not None
        except re.error:
            # invalid regex; fallback to substring
            pass
    elif mode == "word":
        # crude word-token match: split on non-word chars and match full token
        text_tokens = re.findall(r"\w+", text if case_sensitive else text.lower())
        token = alias if case_sensitive else alias.lower()
        return token in text_tokens
    # default: substring
    if not case_sensitive:
        return alias.lower() in text.lower()
    return alias in text


def build_topic_units(
    items: Iterable[ContentItemLite],
    topic_entities: Iterable[TopicEntity],
) -> Tuple[List[TopicUnit], Dict[str, TopicEntity]]:
    """Generate TopicUnit list from items and entity dictionary.

    - Filters topic_entities by enabled=True
    - Each item matches at most 3 topic keys by aliases/mode
    - Priority order: entity.type (company > product > theme > others), then entity.priority desc
    Returns (units, entity_by_key).
    """
    entities = [e for e in topic_entities if getattr(e, "enabled", True)]
    entity_by_key: Dict[str, TopicEntity] = {e.key: e for e in entities}
    units: List[TopicUnit] = []

    for it in items:
        # build match text
        text_parts = [it.title or ""]
        if it.summary:
            text_parts.append(it.summary)
        if it.tags:
            text_parts.append(" ".join(it.tags))
        text = " ".join(x for x in text_parts if x)

        matches: List[Tuple[str, int, int]] = []  # (key, type_rank, priority)
        for e in entities:
            # entity-level source scoping can be considered later (sources.include/exclude)
            mode = (e.match.mode or "substring").lower() if e.match else "substring"
            case_sensitive = bool(getattr(e.match, "case_sensitive", False))
            found = False
            for alias in (e.aliases or []):
                if _match_alias(alias, text, mode, case_sensitive):
                    found = True
                    break
            if found:
                type_rank = _TYPE_PRIORITY.get((e.type or "").lower(), 0)
                matches.append((e.key, type_rank, int(getattr(e, "priority", 0))))

        # sort and pick top 3 by (type_rank desc, priority desc)
        matches.sort(key=lambda t: (t[1], t[2]), reverse=True)
        seen_keys = set()
        for key, _tr, _pr in matches:
            if key in seen_keys:
                continue
            seen_keys.add(key)
            e = entity_by_key.get(key)
            if not e:
                continue
            # type weight: entity.weights.type_weight (if provided) else default mapping
            ttype = (e.type or "").lower()
            type_weight = getattr(e.weights, "type_weight", None)
            if type_weight is None or type_weight == 0:
                type_weight = _DEFAULT_TYPE_WEIGHT.get(ttype, 0.9)

            units.append(
                TopicUnit(
                    topic_key=key,
                    item_id=it.id,
                    source_name=it.source_name,
                    source_type=it.source_type,
                    source_priority=float(it.source_priority or 1.0),
                    publish_time=it.publish_time,
                    topic_type=e.type or "",
                    type_weight=float(type_weight),
                )
            )
            if len(seen_keys) >= 3:
                break

    return units, entity_by_key


def aggregate_topics(
    units: Iterable[TopicUnit],
    since_days: int,
    now: Optional[datetime] = None,
) -> Dict[str, HotTopic]:
    """Aggregate TopicUnit into HotTopic per topic_key and compute score.

    Scoring per unit:
        weight = 1.0 * source_priority * type_weight * recency_decay
        recency_decay = 1.0 if publish_time is None
                        else max(0, 1 - delta_days / since_days)
    Only positive-weight contributions are considered.

    Important: Units with publish_time outside the window (delta_days >= since_days)
    are completely ignored — they do not contribute to score, article_count,
    source_count, time range, or item_ids. Units with publish_time=None are
    treated as latest (recency_decay=1.0).
    """
    now = now or datetime.utcnow()
    topic_map: Dict[str, Dict[str, any]] = {}

    for u in units:
        if u.publish_time is None:
            decay = 1.0
            ts = now
        else:
            delta_days = max(0.0, (now - u.publish_time).total_seconds() / 86400.0)
            # if outside window -> skip entirely
            if since_days > 0 and delta_days >= since_days:
                # Do not count this unit in any aggregation metric
                continue
            decay = 1.0 - (delta_days / since_days) if since_days > 0 else 1.0
            ts = u.publish_time

        weight = 1.0 * float(u.source_priority) * float(u.type_weight) * float(decay)
        if weight <= 0:
            continue

        d = topic_map.setdefault(
            u.topic_key,
            {
                "score": 0.0,
                "items": set(),
                "sources": set(),
                "latest": None,
                "earliest": None,
                "topic_type": u.topic_type,
            },
        )
        d["score"] += weight
        d["items"].add(u.item_id)
        d["sources"].add(u.source_name)
        # update time range (use ts which may be now for None pub time)
        if ts is not None:
            if d["latest"] is None or ts > d["latest"]:
                d["latest"] = ts
            if d["earliest"] is None or ts < d["earliest"]:
                d["earliest"] = ts

    # Convert to HotTopic with placeholder display_name (to be filled upstream)
    out: Dict[str, HotTopic] = {}
    for key, d in topic_map.items():
        out[key] = HotTopic(
            topic_key=key,
            display_name=key,
            score=float(d["score"]),
            article_count=len(d["items"]),
            source_count=len(d["sources"]),
            latest_time=d.get("latest"),
            earliest_time=d.get("earliest"),
            item_ids=list(d["items"]),
            meta={"topic_type": d.get("topic_type")},
        )
    return out


def select_hot_topics(
    topics: Iterable[HotTopic],
    limit: int = 5,
    min_articles: int = 2,
) -> List[HotTopic]:
    """Filter and rank hot topics by score.

    - drop article_count < min_articles
    - sort by score desc, then latest_time desc
    - return top-K
    """
    lst = [t for t in topics if (t.article_count >= min_articles)]
    def _time_key(dt: Optional[datetime]) -> float:
        return dt.timestamp() if isinstance(dt, datetime) else 0.0
    lst.sort(key=lambda t: (t.score, _time_key(t.latest_time)), reverse=True)
    return lst[: max(0, int(limit))]


def analyze_hotspots(
    items: Sequence[ContentItemLite],
    settings: Settings,
    since_days: int = 7,
    limit: int = 5,
    watchlist: Optional[str] = None,
    min_articles: int = 2,
) -> HotspotResult:
    """Analyze hotspots for in-memory content items.

    - items: content list prepared by the caller
    - settings: provides topic_entities / topic_watchlists
    - since_days: analysis window
    - limit: number of topics to return
    - watchlist: if given, restrict topics to the named watchlist
    - min_articles: minimal number of articles per topic to be considered hot
      (passed through to select_hot_topics)
    """
    # Select entities (enabled only)
    entities = [e for e in (settings.topic_entities or []) if getattr(e, "enabled", True)]
    if watchlist:
        wl = (settings.topic_watchlists or {}).get(watchlist) or []
        wl_set = set(wl)
        entities = [e for e in entities if e.key in wl_set]

    units, entity_by_key = build_topic_units(items, entities)
    topic_map = aggregate_topics(units, since_days)

    # Fill display_name and optional meta from entity
    for key, ht in topic_map.items():
        ent = entity_by_key.get(key)
        if ent:
            name = ent.labels.get("zh") or ent.labels.get("en") or key
            ht.display_name = name
            # add sectors/priority/type to meta
            ht.meta.setdefault("sectors", list(getattr(ent, "sectors", []) or []))
            ht.meta.setdefault("priority", int(getattr(ent, "priority", 0)))
            ht.meta.setdefault("topic_type", getattr(ent, "type", None))

    top = select_hot_topics(list(topic_map.values()), limit=limit, min_articles=min_articles)
    return HotspotResult(window_days=int(since_days), generated_at=datetime.utcnow(), topics=top)


def hotspot_result_to_dict(
    result: HotspotResult,
    items_by_id: Optional[Dict[str, ContentItemLite]] = None,
    max_samples_per_topic: int = 3,
) -> Dict[str, any]:
    """Convert HotspotResult to a JSON-serializable dict.

    - If items_by_id is provided, include up to max_samples_per_topic representative
      items per topic under "sample_items" with id/source/title/publish_time.
    """
    items_by_id = items_by_id or {}
    out: Dict[str, any] = {
        "window_days": int(result.window_days),
        "generated_at": result.generated_at.isoformat(),
        "topic_count": len(result.topics or []),
        "topics": [],
    }
    for t in result.topics or []:
        td: Dict[str, any] = {
            "topic_key": t.topic_key,
            "display_name": t.display_name,
            "score": float(t.score),
            "article_count": int(t.article_count),
            "source_count": int(t.source_count),
            "latest_time": t.latest_time.isoformat() if t.latest_time else None,
            "earliest_time": t.earliest_time.isoformat() if t.earliest_time else None,
            "meta": t.meta or {},
            "sample_items": [],
        }
        cnt = 0
        for iid in t.item_ids:
            it = items_by_id.get(iid)
            if not it:
                continue
            td["sample_items"].append({
                "id": it.id,
                "source_name": it.source_name,
                "source_type": it.source_type,
                "source_priority": float(it.source_priority),
                "title": it.title,
                "publish_time": it.publish_time.isoformat() if it.publish_time else None,
            })
            cnt += 1
            if cnt >= max(0, int(max_samples_per_topic)):
                break
        out["topics"].append(td)
    return out
