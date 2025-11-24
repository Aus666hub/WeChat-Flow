from __future__ import annotations

"""
连接器基础定义：
- RawItem：统一的原始线索数据结构。
- BaseFetcher：连接器应实现的最小接口（面向RSS/网页等）。
"""

from dataclasses import dataclass
from typing import Protocol, Optional, List


@dataclass
class RawItem:
    """从互联网抓取到的最小线索结构。

    字段说明：
    - source: 来源标识（例如 "36kr"、"ifanr"）
    - url: 原文链接（绝对URL）
    - title: 标题（若缺失则以URL兜底）
    - published_at: 发布时间（ISO8601字符串；缺失则为None）
    - summary: 摘要/导语（可为空）
    - raw_html: 抓取到的原始HTML（可为空，部分RSS只提供摘要时为空）
    """

    source: str
    url: str
    title: str
    published_at: Optional[str] = None
    summary: Optional[str] = None
    raw_html: Optional[str] = None


class BaseFetcher(Protocol):
    """连接器协议：实现 fetch 方法返回 RawItem 列表。"""

    def fetch(self, *, limit: int = 50, hours: int = 24) -> List[RawItem]:
        ...

