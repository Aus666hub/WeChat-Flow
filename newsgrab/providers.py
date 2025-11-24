from __future__ import annotations

"""
本模块定义 newsgrab 项目中的“搜索/抓取”抽象层：
- SearchResult / PageDoc：统一的数据结构（基于 pydantic.BaseModel）
- SearchProvider / ScrapeProvider：统一的接口（Protocol/协议）

通过这一层抽象，我们可以在不修改上层 pipeline 的前提下，
自由切换底层实现（例如 RSS 搜索、本地抓取、第三方搜索 API 等），
后续会逐步用这些 Provider 替换对 Firecrawl 的直接依赖。

注意：本文件只定义模型与接口，不做任何网络请求或外部依赖调用。
"""

from typing import List, Optional, Protocol, runtime_checkable
from datetime import datetime

from pydantic import BaseModel, Field


class SearchResult(BaseModel):
    """搜索 Provider 返回的统一结果模型。

    用于承载“站内/站外搜索”返回的一条候选新闻信息，
    便于上层 pipeline 不关心底层实现细节（RSS/NewsAPI/自研搜索 等）。
    """

    # 必须字段：新闻原文 URL
    url: str
    # 标题（来自搜索结果，不一定等同于页面最终的 <title>）
    title: Optional[str] = Field(default=None)
    # 搜索引擎或数据源返回的摘要片段（可选）
    snippet: Optional[str] = Field(default=None)
    # 解析出的来源域名，例如 "reuters.com"（可选）
    source_domain: Optional[str] = Field(default=None)
    # 若搜索层能给出发布时间就在此填写；否则留空，交给后续 pubtime 模块处理（可选）
    published_at: Optional[datetime] = Field(default=None)


class PageDoc(BaseModel):
    """抓取 Provider 返回的统一页面文档模型。

    对某个 URL 抓取后的核心内容载体，既可承载结构化字段（标题/时间），
    也可保留原始数据（raw）以便后续排查与调试。
    """

    # 页面 URL（抓取入口）
    url: str
    # 页面最终标题（可选）
    title: Optional[str] = Field(default=None)
    # 抽取后的正文 Markdown 文本（可选）
    markdown: Optional[str] = Field(default=None)
    # 原始 HTML 或经过清洗的 HTML（可选；具体含义由具体实现决定）
    html: Optional[str] = Field(default=None)
    # 页面内容的简短摘要（可选）
    summary: Optional[str] = Field(default=None)
    # 页面解析出的发布时间（可选）
    published_at: Optional[datetime] = Field(default=None)
    # 原始底层数据（例如底层库返回的完整 JSON），便于 debug（可选）
    raw: Optional[dict] = Field(default=None)


@runtime_checkable
class SearchProvider(Protocol):
    """搜索提供者接口（协议）。

    负责根据站点、关键词、时间窗口，返回候选文章列表（SearchResult）。
    不关心底层实现是 RSS、第三方搜索 API、还是自研索引。
    """

    def search(
        self,
        site: str,
        keywords: List[str],
        since: Optional[datetime] = None,
        limit: int = 20,
    ) -> List[SearchResult]:
        """根据站点与关键词进行搜索，返回统一格式的搜索结果列表。

        :param site: 站点域名，例如 'reuters.com'。
        :param keywords: 关键词列表，例如 ['NVIDIA', 'TSMC']。
        :param since: 起始时间（可选）；实现可据此过滤较早的结果。
        :param limit: 返回结果数量上限，默认 20。
        :return: SearchResult 列表，按实现自身的排序策略排列。
        """
        ...


@runtime_checkable
class ScrapeProvider(Protocol):
    """抓取提供者接口（协议）。

    负责对指定 URL 进行抓取与内容解析，并返回 PageDoc。
    具体抓取方式可以是 HTTP 直抓、浏览器渲染抓取、或第三方服务代理等。
    """

    def scrape(self, url: str) -> PageDoc:
        """对指定 URL 进行抓取，返回统一格式的页面内容。

        :param url: 需要抓取的网页地址。
        :return: PageDoc，包含正文、标题、发布时间等可用字段。
        """
        ...

