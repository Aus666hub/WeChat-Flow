from __future__ import annotations

from typing import Dict, Optional, List
from datetime import datetime
import logging

from notion_client import Client

from .notion_sink import NotionSink, TITLE_CAND
from .hotspots import HotspotResult, ContentItemLite


WINDOW_CAND = ["WindowDays", "窗口天数"]
GENERATED_AT_CAND = ["GeneratedAt", "生成时间"]
TOPIC_COUNT_CAND = ["TopicCount", "主题数"]
WATCHLIST_CAND = ["Watchlist", "监控清单"]


logger = logging.getLogger(__name__)


class HotspotNotionSink:
    """Writer for hotspot leaderboards to a dedicated Notion database.

    Minimal and resilient: sets Title and appends blocks with a readable list.
    Attempts to fill optional properties (window/topic_count/generated_at/watchlist) if present.
    """

    def __init__(self, token: str, database_id: str):
        self.cli = Client(auth=token, notion_version="2022-06-28")
        self.dbid = database_id
        # reuse NotionSink's property alias resolution
        self._alias = NotionSink(token, database_id)

    def _fmt_dt(self, dt: Optional[datetime]) -> str:
        try:
            return dt.strftime("%Y-%m-%d") if dt else "-"
        except Exception:
            return "-"

    def _build_properties(
        self,
        title: str,
        *,
        window_days: int,
        topic_count: int,
        generated_at: datetime,
        watchlist: Optional[str],
    ) -> Dict:
        props: Dict = {}
        # title
        tname, _ = self._alias._find_prop(TITLE_CAND, expected_type="title")
        if tname:
            props[tname] = {"title": [{"text": {"content": title}}]}
        # optional numeric/date/text props
        wname, wmeta = self._alias._find_prop(WINDOW_CAND, expected_type=None)
        if wname:
            if (wmeta or {}).get("type") == "number":
                props[wname] = {"number": int(window_days)}
            else:
                props[wname] = {"rich_text": [{"text": {"content": str(window_days)}}]}
        c_name, c_meta = self._alias._find_prop(TOPIC_COUNT_CAND, expected_type=None)
        if c_name:
            if (c_meta or {}).get("type") == "number":
                props[c_name] = {"number": int(topic_count)}
            else:
                props[c_name] = {"rich_text": [{"text": {"content": str(topic_count)}}]}
        g_name, g_meta = self._alias._find_prop(GENERATED_AT_CAND, expected_type="date")
        if g_name:
            if (g_meta or {}).get("type") == "date":
                props[g_name] = {"date": {"start": generated_at.strftime("%Y-%m-%dT%H:%M:%SZ")}}
            else:
                props[g_name] = {"rich_text": [{"text": {"content": generated_at.strftime("%Y-%m-%d %H:%M")}}]}
        if watchlist:
            w_prop, w_meta = self._alias._find_prop(WATCHLIST_CAND, expected_type=None)
            if w_prop:
                if (w_meta or {}).get("type") == "select":
                    props[w_prop] = {"select": {"name": watchlist}}
                elif (w_meta or {}).get("type") == "multi_select":
                    props[w_prop] = {"multi_select": [{"name": watchlist}]}
                else:
                    props[w_prop] = {"rich_text": [{"text": {"content": watchlist}}]}
        return props

    def _topic_block(self, idx: int, title: str, key: str, score: float, art_cnt: int, src_cnt: int, earliest: Optional[datetime], latest: Optional[datetime], children: Optional[List[Dict]] = None):
        header = f"{idx}) {title} ({key}) — Score {score:.3f}, Articles {art_cnt}, Sources {src_cnt}, Time {self._fmt_dt(earliest)} ~ {self._fmt_dt(latest)}"
        return {
            "object": "block",
            "type": "toggle",
            "toggle": {
                "rich_text": [{"type": "text", "text": {"content": header}}],
                "children": children or [],
            },
        }

    def _sample_item_block(self, it: ContentItemLite):
        # Build a bulleted list item with a page mention (if possible) and readable text
        rich_parts: List[Dict] = []
        # Notion page mention
        try:
            if it.id:
                rich_parts.append({"type": "mention", "mention": {"page": {"id": it.id}}})
                rich_parts.append({"type": "text", "text": {"content": " "}})
        except Exception:
            pass
        # Fallback/readable content
        text = f"[{it.source_name}] {it.title}"
        rich_parts.append({"type": "text", "text": {"content": text}})
        if it.publish_time:
            rich_parts.append({"type": "text", "text": {"content": f"  ({self._fmt_dt(it.publish_time)})"}})
        return {
            "object": "block",
            "type": "bulleted_list_item",
            "bulleted_list_item": {"rich_text": rich_parts},
        }

    def create_leaderboard_page(
        self,
        result: HotspotResult,
        *,
        items_by_id: Optional[Dict[str, ContentItemLite]] = None,
        watchlist: Optional[str] = None,
    ) -> Optional[str]:
        """Create a new page in the hotspots DB with a readable leaderboard.

        Returns created page_id or None on failure.
        """
        items_by_id = items_by_id or {}
        ts = result.generated_at.strftime("%Y-%m-%d")
        suffix = f" | {watchlist}" if watchlist else ""
        title = f"Hotspots {ts} ({result.window_days}d){suffix}"
        try:
            props = self._build_properties(
                title,
                window_days=int(result.window_days),
                topic_count=len(result.topics or []),
                generated_at=result.generated_at,
                watchlist=watchlist,
            )
            created = self.cli.pages.create(parent={"database_id": self.dbid}, properties=props)
            page_id = created.get("id")
        except Exception as e:
            logger.warning("failed to create hotspots page: %s", e)
            return None

        # Build and append blocks
        blocks: List[Dict] = []
        # Heading
        blocks.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {"rich_text": [{"type": "text", "text": {"content": f"热点榜单（近{result.window_days}天）"}}]},
        })
        # Summary paragraph
        blocks.append({
            "object": "block",
            "type": "paragraph",
            "paragraph": {
                "rich_text": [
                    {"type": "text", "text": {"content": f"Generated at: {result.generated_at.strftime('%Y-%m-%d %H:%M UTC')}  |  Topics: {len(result.topics or [])}"}}
                ]
            },
        })

        # Topics
        for idx, t in enumerate(result.topics or [], 1):
            children: List[Dict] = []
            cnt = 0
            for iid in t.item_ids:
                it = items_by_id.get(iid)
                if not it:
                    continue
                children.append(self._sample_item_block(it))
                cnt += 1
                if cnt >= 3:
                    break
            t_block = self._topic_block(idx, t.display_name, t.topic_key, t.score, t.article_count, t.source_count, t.earliest_time, t.latest_time, children=children)
            blocks.append(t_block)

        # Append heading + paragraph + topic blocks (if not already appended)
        try:
            self.cli.blocks.children.append(block_id=page_id, children=blocks)  # type: ignore
        except Exception:
            # ignore append errors
            pass
        return page_id
