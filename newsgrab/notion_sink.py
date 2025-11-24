from __future__ import annotations

from typing import Dict, Any, Optional, List
import logging
from .config import load_settings, Settings
from notion_client import Client
from weflow.platforms.notion.client import NotionClient as WFNotion
from .models import NotionItem


TITLE_CAND = ["文档名称", "Title", "名称", "Name", "新闻标题"]
PUBLISH_CAND = ["PublishTime", "发布时间"]
SOURCE_CAND = ["Source", "来源"]
URL_CAND = ["URL", "网址"]
SECTION_CAND = ["Section", "栏目", "类别"]
# Allow both Category and Section style fields
CATEGORY_CAND = ["Category", "分类"]
# Default status write support
STATUS_CAND = ["状态", "Status", "status"]
TAGS_CAND = ["Tags", "标签"]
SUMMARY_CAND = ["Summary", "摘要"]
FULLTEXT_CAND = ["FullText", "正文"]
PAYWALL_CAND = ["Paywall", "付费"]
INGESTED_CAND = ["IngestedAt", "创建时间"]
HASH_CAND = ["Hash", "指纹"]


class NotionSink:
    def __init__(self, token: str, database_id: str, settings: Optional[Settings] = None) -> None:
        # Use modern Notion version to ensure properties schema is returned
        self.cli = Client(auth=token, notion_version="2022-06-28")
        self.dbid = database_id
        self._wf = WFNotion(token)
        self._props = self.cli.databases.retrieve(database_id)
        self._settings = settings
        self._logger = logging.getLogger(__name__)

    # --- Defaults config resolution ---
    def _resolve_defaults_for_page(self, *, source_domain: Optional[str]) -> Dict[str, Any]:
        """Resolve default values and field candidates for status/category via config.

        Priority (highest -> lowest):
        - per-database defaults (config.notion_databases[].id == self.dbid)
        - global notion_defaults
        Fallback values remain 草稿/Draft for status and 新闻/News for category.
        Returns a dict with keys: status_value, status_en_value, category_value, category_en_value,
        status_field_candidates, category_field_candidates.
        """
        if self._settings is None:
            self._settings = load_settings()
        s = self._settings
        global_defaults = s.notion_defaults or {}
        db_defaults = {}
        try:
            for it in (s.notion_databases or []):
                if str(it.get("id")) == str(self.dbid):
                    db_defaults = (it.get("defaults") or {})
                    break
        except Exception:
            db_defaults = {}

        def _merge(section: str, fallback_field_cands: List[str], fallback_val: str, fallback_en: str):
            base = global_defaults.get(section, {}) if isinstance(global_defaults, dict) else {}
            over = db_defaults.get(section, {}) if isinstance(db_defaults, dict) else {}
            # values
            val = over.get("value") or base.get("value") or fallback_val
            en = over.get("en_value") or base.get("en_value") or fallback_en
            # field candidates
            fc = []
            try:
                if isinstance(base.get("field_candidates"), list):
                    fc.extend([str(x) for x in base.get("field_candidates")])
            except Exception:
                pass
            try:
                if isinstance(over.get("field_candidates"), list):
                    fc.extend([str(x) for x in over.get("field_candidates")])
            except Exception:
                pass
            # merge with built-ins, preserve order uniqueness
            merged = list(dict.fromkeys((fc or []) + fallback_field_cands))
            return val, en, merged

        st_val, st_en, st_cands = _merge("status", ["状态", "Status"], "草稿", "Draft")
        cat_val, cat_en, cat_cands = _merge("category", ["分类", "栏目", "Section", "Category"], "新闻", "News")
        return {
            "status_value": st_val,
            "status_en_value": st_en,
            "category_value": cat_val,
            "category_en_value": cat_en,
            "status_field_candidates": st_cands,
            "category_field_candidates": cat_cands,
        }

    def _find_prop(self, cands, expected_type: str | None = None):
        props = self._props.get("properties", {})
        # 1) exact name
        for name in cands:
            if name in props:
                return name, props[name]
        # 2) case-insensitive / substring (处理 "A | B"、"A/B" 等双语命名)
        for k, v in props.items():
            key_norm = k.lower().replace(" ", "")
            for cand in cands:
                c = cand.lower().replace(" ", "")
                if c in key_norm:
                    return k, v
        # 3) fallback by type
        if expected_type:
            by_type = [(k, v) for k, v in props.items() if v.get("type") == expected_type]
            if by_type:
                # choose the first (each DB has exactly one title; for others we pick first)
                return by_type[0]
        return None, None

    def _map_properties(self, item: NotionItem) -> Dict[str, Any]:
        props = {}
        # title
        title_name, title_meta = self._find_prop(TITLE_CAND, expected_type="title")
        if title_name:
            props[title_name] = {"title": [{"text": {"content": item.title}}]}
        # url
        url_name, url_meta = self._find_prop(URL_CAND)
        if url_name:
            if url_meta.get("type") == "url":
                props[url_name] = {"url": item.url}
            else:
                props[url_name] = {"rich_text": [{"text": {"content": item.url}}]}
        # source
        src_name, _ = self._find_prop(SOURCE_CAND)
        if src_name:
            props[src_name] = {"rich_text": [{"text": {"content": item.source}}]}
        # publish date
        pub_name, _ = self._find_prop(PUBLISH_CAND, expected_type="date")
        if pub_name and item.publish_time:
            props[pub_name] = {"date": {"start": item.publish_time}}
        # section
        # prefer an explicit Section/栏目/类别 property; Category will be handled as default below
        sec_name, sec_meta = self._find_prop(SECTION_CAND)
        if sec_name and item.section:
            if sec_meta.get("type") == "select":
                props[sec_name] = {"select": {"name": item.section}}
            else:
                props[sec_name] = {"rich_text": [{"text": {"content": item.section}}]}
        # tags
        tag_name, tag_meta = self._find_prop(TAGS_CAND)
        if tag_name and item.tags:
            if tag_meta.get("type") == "multi_select":
                props[tag_name] = {"multi_select": [{"name": t} for t in item.tags]}
            else:
                props[tag_name] = {"rich_text": [{"text": {"content": ", ".join(item.tags)}}]}
        # summary
        sum_name, _ = self._find_prop(SUMMARY_CAND)
        if sum_name and item.summary:
            props[sum_name] = {"rich_text": [{"text": {"content": item.summary}}]}
        # fulltext
        full_name, _ = self._find_prop(FULLTEXT_CAND)
        if full_name and item.full_text:
            props[full_name] = {"rich_text": [{"text": {"content": item.full_text[:1800]}}]}
        # paywall
        pay_name, _ = self._find_prop(PAYWALL_CAND, expected_type="checkbox")
        if pay_name:
            props[pay_name] = {"checkbox": bool(item.paywall)}
        # screenshot url
        # not mandatory
        return props

    def _hash_prop(self) -> Optional[str]:
        name, meta = self._find_prop(HASH_CAND)
        return name

    def upsert(self, item: NotionItem) -> str:
        """Insert or update by Hash property. Returns page_id."""
        hash_prop = self._hash_prop()
        page_id = None
        url_prop, _ = self._find_prop(URL_CAND, expected_type="url")
        if hash_prop:
            # query by hash (use wrapper client for compatibility)
            q = self._wf.query_database(self.dbid, filter={"property": hash_prop, "rich_text": {"equals": item.hash}}, page_size=1)
            results = q.get("results", [])
            if results:
                page_id = results[0]["id"]
            # fallback by URL if no match
            elif url_prop:
                q2 = self._wf.query_database(self.dbid, filter={"property": url_prop, "url": {"equals": item.url}}, page_size=1)
                r2 = q2.get("results", [])
                if r2:
                    page_id = r2[0]["id"]

        props = self._map_properties(item)
        if hash_prop:
            props[hash_prop] = {"rich_text": [{"text": {"content": item.hash}}]}

        # Apply defaults only for new pages, to avoid overriding human edits
        if not page_id:
            # Apply configurable defaults for Status/Category without overriding human edits
            try:
                self._apply_default_status_and_category(props, source_domain=item.source)
            except Exception:
                # keep resilient even if config is malformed
                self._apply_default_status_and_category(props, source_domain=None)

        if page_id:
            self.cli.pages.update(page_id=page_id, properties=props)
            return page_id
        else:
            created = self.cli.pages.create(
                **{
                    "parent": {"database_id": self.dbid},
                    "properties": props,
                }
            )
            return created.get("id")

    # --- Defaults for Status/Category ---
    def _available_option_name(self, meta: Dict[str, Any], candidates: List[str]) -> Optional[str]:
        """Pick the first available option name from candidates for select/multi_select/status.
        Returns the matched option name (preserves DB's exact casing), or None.
        """
        ptype = meta.get("type")
        if ptype not in ("select", "multi_select", "status"):
            return None
        bucket = meta.get(ptype) or {}
        options = bucket.get("options") or []
        # Build a lowercase map for quick lookup
        opt_by_lower = {str(o.get("name", "")).lower(): o.get("name") for o in options if o.get("name")}
        for cand in candidates:
            if cand.lower() in opt_by_lower:
                return opt_by_lower[cand.lower()]
        return None

    def _apply_default_status_and_category(self, props: Dict[str, Any], *, source_domain: Optional[str]) -> None:
        """Set default Status/Category for new pages based on config defaults.
        - Only applies if property exists in schema and not already set in props.
        - Values are resolved via _resolve_defaults_for_page with fallback to 草稿/新闻.
        """
        defaults = self._resolve_defaults_for_page(source_domain=source_domain)
        # resolve field candidates (merge config + built-ins)
        st_field_cands = defaults.get("status_field_candidates") or ["状态", "Status"]
        cat_field_cands = defaults.get("category_field_candidates") or ["分类", "栏目", "Section", "Category"]

        # Default Status
        st_name, st_meta = self._find_prop(st_field_cands, expected_type="status")
        if st_name and st_name not in props:
            # Prefer configured zh/en, then common fallbacks
            st_val = defaults.get("status_value") or "草稿"
            st_en = defaults.get("status_en_value") or "Draft"
            st_choice = self._available_option_name(st_meta, [st_val, st_en, "未开始", "To-do", "Todo"])
            if st_choice and st_meta.get("type") == "status":
                props[st_name] = {"status": {"name": st_choice}}
            elif st_choice and st_meta.get("type") == "select":
                # Some DBs may have Status as a select
                props[st_name] = {"select": {"name": st_choice}}
            elif st_meta.get("type") not in ("status", "select"):
                # Fallback to rich_text if mismatched type
                props[st_name] = {"rich_text": [{"text": {"content": st_val}}]}

        # Default Category/Section
        cat_name, cat_meta = self._find_prop(cat_field_cands + SECTION_CAND)
        if cat_name and cat_name not in props:
            # prefer configured zh/en
            cat_val = defaults.get("category_value") or "新闻"
            cat_en = defaults.get("category_en_value") or "News"
            cat_choice = None
            if cat_meta.get("type") in ("select", "multi_select"):
                cat_choice = self._available_option_name(cat_meta, [cat_val, cat_en])
            if cat_meta.get("type") == "select":
                if cat_choice:
                    props[cat_name] = {"select": {"name": cat_choice}}
                else:
                    props[cat_name] = {"select": {"name": cat_val}}
            elif cat_meta.get("type") == "multi_select":
                if cat_choice:
                    props[cat_name] = {"multi_select": [{"name": cat_choice}]}
                else:
                    props[cat_name] = {"multi_select": [{"name": cat_val}]}
            else:
                props[cat_name] = {"rich_text": [{"text": {"content": cat_val}}]}

    # --- Helper: body blocks ---
    def has_children(self, page_id: str) -> bool:
        try:
            res = self.cli.blocks.children.list(page_id, page_size=1)  # type: ignore
            return bool(res.get("results"))
        except Exception:
            return False

    def append_metadata_children(self, page_id: str, *, url: str | None, source: str | None, publish_time: str | None) -> None:
        children = []
        if url:
            children.append({
                "object": "block",
                "type": "bookmark",
                "bookmark": {"url": url},
            })
        parts = []
        if source:
            parts.append(f"来源：{source}")
        if publish_time:
            parts.append(f"发布时间：{publish_time}")
        if parts:
            children.append({
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": " | ".join(parts)}}]},
            })
        if not children:
            return
        try:
            self.cli.blocks.children.append(page_id, children=children)  # type: ignore
        except Exception:
            # ignore append errors to keep pipeline resilient
            pass
