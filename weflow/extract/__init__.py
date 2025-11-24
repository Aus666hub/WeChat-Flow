"""
正文抽取：
- 提供从 URL/HTML 抽取主体文本、标题校正、发布时间与图片列表的工具函数。
"""

from .article import ExtractedArticle, extract_from_url, extract_from_html

__all__ = ["ExtractedArticle", "extract_from_url", "extract_from_html"]

