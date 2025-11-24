"""
采集连接器包：
- 统一对外暴露的 `RawItem` 数据结构与若干具体连接器（例如 RSS）。
"""

from .base import RawItem

__all__ = ["RawItem"]

