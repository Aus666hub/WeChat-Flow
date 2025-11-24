from __future__ import annotations

"""
HttpScrapeProvider：使用 httpx + trafilatura 的本地抓取实现。

职责：
- 发送 HTTP 请求获取 HTML；
- 使用 trafilatura 抽取正文/标题等文本；
- 调用 pubtime 工具解析发布时间；
- 返回统一的 PageDoc 数据模型；
- 若请求失败或状态码异常，抛出 HttpScrapeError（携带 url/status_code/msg）。

备注：
- 本模块可在 pipeline 中作为 ScrapeProvider 接入，替代 Firecrawl 抓取；
- 底部提供最小命令行入口便于本地验证：python -m newsgrab.http_scrape --url <URL>
"""

# 标准库
import logging
import re
import html as _html
from datetime import datetime
from typing import Optional

# 第三方库
import httpx  # HTTP 请求
import trafilatura  # 正文/元数据抽取

# 项目内部
from .providers import PageDoc, ScrapeProvider
from .pubtime import resolve_publish_time


logger = logging.getLogger(__name__)


class HttpScrapeError(Exception):
    """HTTP 抓取异常。

    语义：抓取阶段出现网络/状态码/解析错误。
    - url: 出错的目标 URL
    - status_code: HTTP 状态码（若有；网络错误可为 None）
    - message: 具体错误描述
    """

    def __init__(self, url: str, status_code: Optional[int], message: str) -> None:
        super().__init__(message)
        self.url = url
        self.status_code = status_code
        self.message = message

    def __str__(self) -> str:  # 便于日志打印
        return f"HttpScrapeError(url={self.url}, status={self.status_code}, msg={self.message})"


class HttpScrapeProvider(ScrapeProvider):
    """使用 httpx + trafilatura 的抓取实现。

    - 发送 HTTP GET 并跟随重定向；
    - 非 2xx 状态抛出 HttpScrapeError；
    - 使用 trafilatura.extract 抽取正文，extract_metadata 抽取标题；
    - 解析发布时间（resolve_publish_time）；
    - 返回 PageDoc（含 url/title/markdown/html/summary/published_at/raw）。
    """

    def __init__(self, timeout: float = 10.0, user_agent: Optional[str] = None) -> None:
        self.timeout = float(timeout)
        self.user_agent = user_agent or (
            "Mozilla/5.0 (compatible; NewsgrabBot/0.2; +https://example.invalid)"
        )
        self._client = httpx.Client(
            headers={
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            follow_redirects=True,
            timeout=self.timeout,
        )

    def close(self) -> None:
        """关闭底层 HTTP Client（可选调用）。"""
        try:
            self._client.close()
        except Exception:
            pass

    def _fallback_title(self, html: str) -> Optional[str]:
        """从 <title> 中兜底提取标题。"""
        try:
            m = re.search(r"<title[^>]*>(.*?)</title>", html, flags=re.IGNORECASE | re.DOTALL)
            if m:
                txt = m.group(1)
                return _html.unescape(re.sub(r"\s+", " ", txt)).strip()
        except Exception:
            return None
        return None

    def scrape(self, url: str) -> PageDoc:
        """抓取并抽取单个 URL。

        :raises HttpScrapeError: 网络错误 / 非 2xx 状态 / 抽取异常。
        :return: PageDoc（包含正文/标题/发布时间等）。
        """
        try:
            resp = self._client.get(url)
        except httpx.RequestError as e:
            logger.warning("HTTP 请求失败 url=%s error=%s", url, e)
            raise HttpScrapeError(url=url, status_code=None, message=str(e)) from e

        if resp.status_code < 200 or resp.status_code >= 300:
            # 非 2xx 状态码：抛出带状态码的异常，便于上层识别 429 等场景
            raise HttpScrapeError(url=url, status_code=resp.status_code, message=f"HTTP {resp.status_code}")

        html = resp.text or ""

        # 抽取正文（采用 trafilatura 默认配置；favor_recall=True 在部分站点召回更高）
        try:
            extracted = trafilatura.extract(
                html,
                include_comments=False,
                include_tables=False,
                favor_recall=True,
            )
        except Exception as e:
            logger.warning("正文抽取失败 url=%s error=%s", url, e)
            raise HttpScrapeError(url=url, status_code=resp.status_code, message=f"extract fail: {e}") from e

        # 抽取元数据（标题等）；若失败则退回 <title>
        title = None
        try:
            meta = trafilatura.extract_metadata(html)
            if meta is not None:
                title = getattr(meta, "title", None)
        except Exception:
            title = None
        if not title:
            title = self._fallback_title(html)

        # 发布时间解析：优先 URL / meta；解析不到则 None
        publish_dt: Optional[datetime] = None
        try:
            iso = resolve_publish_time(url)
            if iso:
                publish_dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except Exception:
            publish_dt = None

        # 组装 PageDoc；raw 中保留状态码等调试信息
        return PageDoc(
            url=url,
            title=title,
            markdown=extracted or None,
            html=html,
            summary=None,
            published_at=publish_dt,
            raw={"status": resp.status_code},
        )


def main() -> int:
    """命令行测试入口：抓取并打印标题/发布时间/正文前几行。"""
    import argparse

    ap = argparse.ArgumentParser(prog="http_scrape", description="本地 HTTP 抓取测试（httpx + trafilatura）")
    ap.add_argument("--url", required=True, help="要抓取的文章 URL")
    args = ap.parse_args()

    provider = HttpScrapeProvider()
    try:
        doc = provider.scrape(args.url)
    except Exception as e:
        print(f"抓取失败：{e}")
        return 2
    finally:
        provider.close()

    print(f"标题: {doc.title or '-'}")
    print(f"发布时间: {doc.published_at or '-'}")
    preview = (doc.markdown or doc.html or "").strip()
    preview = preview[:500] + ("..." if len(preview) > 500 else "")
    print(f"正文预览: {preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

