from __future__ import annotations

"""
Notion 客户端：
- 负责创建数据库页面，并提供一个极简的 Markdown → Notion Blocks 转换方法。
- MVP 仅支持常见块类型（标题、段落、无序列表）。后续可扩展图片、代码块等。
"""

import os
from typing import Dict, List, Optional, Any

import requests


class NotionClient:
    def __init__(self, token: str, notion_version: str = "2022-06-28") -> None:
        # 保存 Token、API 基础路径与版本
        self.token = token
        self.base = "https://api.notion.com/v1"
        self.version = notion_version
        # 使用独立会话，默认不走系统代理（避免公司代理阻断）
        self.session = requests.Session()
        trust_env = os.getenv("NOTION_TRUST_ENV", "false").lower() not in ("false", "0", "no", "off")
        self.session.trust_env = trust_env

    def _headers(self) -> Dict[str, str]:
        # 组装认证与版本信息
        return {
            "Authorization": f"Bearer {self.token}",
            "Notion-Version": self.version,
            "Content-Type": "application/json",
        }

    def get_database(self, database_id: str) -> Dict:
        """获取数据库的 schema（属性定义），便于动态匹配标题/状态等字段名。"""
        url = f"{self.base}/databases/{database_id}"
        resp = self.session.get(url, headers=self._headers(), timeout=60)
        resp.raise_for_status()
        return resp.json()

    def get_title_property_name(self, database_id: str) -> str:
        """返回该数据库的标题属性名（Notion 每个数据库恰有一个 title 属性）。"""
        db = self.get_database(database_id)
        props: Dict[str, Dict] = db.get("properties", {})
        for name, meta in props.items():
            if meta.get("type") == "title":
                return name
        # 兜底：常见标题名
        return "文档名称"

    def create_page(self, database_id: str, *, title: str, properties: Optional[Dict] = None, children: Optional[List[Dict]] = None) -> Dict:
        """在指定数据库下创建一个页面，并可附带内容块（children）。
        注意：调用方应尽量传入正确的标题属性名；若未知，我们尝试使用“文档名称”，再退回“Name”。
        """
        url = f"{self.base}/pages"
        props = properties or {}
        # 保证至少存在一个标题属性（优先中文“文档名称”，否则退回“Name”）
        if not any(k in props for k in ("文档名称", "Name")):
            props["文档名称"] = {"title": [{"text": {"content": title}}]}
        payload = {
            "parent": {"database_id": database_id},
            "properties": props,
        }
        if children:
            payload["children"] = children
        resp = self.session.post(url, headers=self._headers(), json=payload, timeout=60)
        try:
            resp.raise_for_status()
        except requests.HTTPError as e:
            # 将 Notion 返回的错误体附加到异常，便于定位属性映射问题
            raise requests.HTTPError(f"Notion create_page error: {e}\nResponse: {resp.text}")
        return resp.json()

    # === 阶段D需要的接口 ===
    def query_database(self, database_id: str, *, filter: Optional[Dict] = None, sorts: Optional[List[Dict]] = None, page_size: int = 50) -> Dict:
        """查询数据库页面列表（带过滤与排序）。"""
        url = f"{self.base}/databases/{database_id}/query"
        payload: Dict = {"page_size": page_size}
        if filter:
            payload["filter"] = filter
        if sorts:
            payload["sorts"] = sorts
        resp = self.session.post(url, headers=self._headers(), json=payload, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def update_page_properties(self, page_id: str, properties: Dict) -> Dict:
        """更新页面的属性（如状态/标签等）。"""
        url = f"{self.base}/pages/{page_id}"
        payload = {"properties": properties}
        resp = self.session.patch(url, headers=self._headers(), json=payload, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def append_children(self, block_id: str, children: List[Dict]) -> Dict:
        """在页面（或块）下追加内容块。"""
        url = f"{self.base}/blocks/{block_id}/children"
        resp = self.session.patch(url, headers=self._headers(), json={"children": children}, timeout=60)
        resp.raise_for_status()
        return resp.json()


def md_to_notion_children(md_text: str) -> List[Dict]:
    """极简 Markdown → Notion Blocks 转换：
    - 支持：二级/三级标题、段落、无序列表。
    - 不支持：图片、代码块、表格（可在后续迭代补充）。
    """
    children: List[Dict] = []
    buffer_list: List[str] = []

    def flush_list():
        # 将缓存的列表项输出为 Notion 的 bulleted_list_item 块
        nonlocal buffer_list
        for item in buffer_list:
            children.append(
                {
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {
                        "rich_text": [{"type": "text", "text": {"content": item}}]
                    },
                }
            )
        buffer_list = []

    for raw in md_text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            # 空行：用于分段或结束列表
            flush_list()
            continue
        if line.startswith("### "):
            flush_list()
            children.append(
                {
                    "object": "block",
                    "type": "heading_3",
                    "heading_3": {"rich_text": [{"type": "text", "text": {"content": line[4:]}}]},
                }
            )
            continue
        if line.startswith("## "):
            flush_list()
            children.append(
                {
                    "object": "block",
                    "type": "heading_2",
                    "heading_2": {"rich_text": [{"type": "text", "text": {"content": line[3:]}}]},
                }
            )
            continue
        if line.startswith("- "):
            # 无序列表项：先放入缓存，遇到空行或其他块再统一输出
            buffer_list.append(line[2:])
            continue
        # 普通段落
        flush_list()
        children.append(
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": line}}]},
            }
        )

    flush_list()
    return children


def json_blocks_to_notion_children(blocks: List[Dict[str, Any]]) -> List[Dict]:
    """将“结构化 JSON 内容块”转换为 Notion Blocks。
    支持的映射：
    - h2 → heading_2
    - h3 → heading_3
    - p → paragraph
    - blockquote → paragraph（降级为普通段落）
    - list_item → bulleted_list_item
    - image → paragraph（以“图片：{caption}”降级占位）

    说明：Notion 的 image 块需提供可访问的 URL；若上游仅为“生成提示”，此处降级为文本更稳妥。
    """
    out: List[Dict] = []
    for it in (blocks or []):
        t = (it or {}).get("type")
        if not t:
            continue
        if t == "h2":
            out.append({
                "object": "block",
                "type": "heading_2",
                "heading_2": {"rich_text": [{"type": "text", "text": {"content": (it.get("content") or "")}}]},
            })
            continue
        if t == "h3":
            out.append({
                "object": "block",
                "type": "heading_3",
                "heading_3": {"rich_text": [{"type": "text", "text": {"content": (it.get("content") or "")}}]},
            })
            continue
        if t == "p" or t == "blockquote":
            out.append({
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": (it.get("content") or "")}}]},
            })
            continue
        if t == "list_item":
            out.append({
                "object": "block",
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": (it.get("content") or "")}}]},
            })
            continue
        if t == "image":
            cap = (it or {}).get("caption") or (it or {}).get("prompt") or "图片"
            out.append({
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": f"图片：{cap}"}}]},
            })
            continue
        # 其他未知类型：降级为普通段落
        out.append({
            "object": "block",
            "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text", "text": {"content": (it.get("content") or "")}}]},
        })
    return out
