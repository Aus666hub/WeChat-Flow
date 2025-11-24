from __future__ import annotations

"""
选题立项：
- 将高分簇写入 Notion“选题中心”，状态=已立项；可加标签（紧急/置顶）。
- 动态识别数据库属性名（中文优先）。
"""

from dataclasses import dataclass
from typing import List, Dict, Optional

from weflow.platforms.notion.client import NotionClient


@dataclass
class Plan:
    cluster_id: int
    title: str
    url: str
    category: str
    hot: float
    risk: float
    sources: List[str]
    tags: List[str]
    keywords: List[str] | None = None


def _find_prop(props: Dict, names: List[str]) -> Optional[str]:
    for n in names:
        if n in props:
            return n
    return None


def create_notion_plan_page(notion: NotionClient, database_id: str, plan: Plan) -> Dict:
    """在 Notion 数据库创建一条立项记录，并写入核心属性。"""
    db = notion.get_database(database_id)
    props = db.get("properties", {})

    # 字段名探测（中文优先）
    title_prop = None
    for k, v in props.items():
        if v.get("type") == "title":
            title_prop = k
            break
    if not title_prop:
        title_prop = "文档名称"

    cat_prop = _find_prop(props, ["类别", "Industry", "分类"])
    status_prop = _find_prop(props, ["状态", "Status"])  # 置为“已立项”
    tags_prop = _find_prop(props, ["标签", "Tags"])  # multi_select
    kw_prop = _find_prop(props, ["关键词", "Keywords"])  # multi_select/rich_text
    hot_prop = _find_prop(props, ["热度分", "HotScore"])  # number
    risk_prop = _find_prop(props, ["风险分", "RiskScore"])  # number
    src_prop = _find_prop(props, ["来源", "Sources"])  # 作为富文本存多链接

    properties: Dict = {
        title_prop: {"title": [{"text": {"content": plan.title}}]},
    }
    if cat_prop and props.get(cat_prop, {}).get("type") in ("select", "multi_select"):
        if props[cat_prop]["type"] == "select":
            properties[cat_prop] = {"select": {"name": plan.category}}
        else:
            properties[cat_prop] = {"multi_select": [{"name": plan.category}]}
    if status_prop and props.get(status_prop, {}).get("type") == "status":
        # 若库里没有“已立项”选项，Notion会报错；因此仅在存在时写入
        try:
            options = [o.get("name") for o in props[status_prop]["status"]["options"]]
            if "已立项" in options:
                properties[status_prop] = {"status": {"name": "已立项"}}
        except Exception:
            pass
    if tags_prop and props.get(tags_prop, {}).get("type") == "multi_select":
        properties[tags_prop] = {"multi_select": [{"name": t} for t in plan.tags]}
    # 关键词：优先 multi_select，再退回 rich_text/title
    if plan.keywords:
        if kw_prop and props.get(kw_prop, {}).get("type") == "multi_select":
            properties[kw_prop] = {"multi_select": [{"name": k} for k in plan.keywords]}
        elif kw_prop and props.get(kw_prop, {}).get("type") in ("rich_text", "title"):
            properties[kw_prop] = {"rich_text": [{"type": "text", "text": {"content": ", ".join(plan.keywords)}}]}
    if hot_prop and props.get(hot_prop, {}).get("type") == "number":
        properties[hot_prop] = {"number": round(plan.hot, 2)}
    if risk_prop and props.get(risk_prop, {}).get("type") == "number":
        properties[risk_prop] = {"number": round(plan.risk, 2)}
    if src_prop and props.get(src_prop, {}).get("type") in ("rich_text", "title"):
        joined = "\n".join(plan.sources[:10])
        properties[src_prop] = {"rich_text": [{"type": "text", "text": {"content": joined}}]}

    # 在内容中附上来源链接块，便于点击
    children = []
    for u in plan.sources[:5]:
        children.append({
            "object": "block",
            "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text", "text": {"content": u, "link": {"url": u}}}]},
        })

    return notion.create_page(database_id, title=plan.title, properties=properties, children=children)
