from __future__ import annotations

"""
本地抓取实现（仅抓取层）：HttpScrapeProvider
------------------------------------------------
作用：
- 使用 httpx 发送 HTTP 请求，获取网页 HTML；
- 使用 trafilatura 从 HTML 中抽取正文与标题等信息；
- 调用项目内 pubtime 工具解析发布时间；
- 返回统一的 PageDoc 数据模型，供上层（后续 pipeline）使用。

注意：
- 本模块只负责“抓取与抽取”，不接入 CLI/pipeline，不调用 Firecrawl；
- 底部提供一个最小的命令行测试入口，方便快速自测：
  python -m newsgrab.local_scrape --url <URL>
"""

# 标准库
import logging

# 项目内部模块：复用正式的 HttpScrapeProvider 实现
from .http_scrape import HttpScrapeProvider


logger = logging.getLogger(__name__)


def main() -> int:
    """最小命令行测试入口：抓取并打印标题/发布时间/正文前几行。

    用法：
        python -m newsgrab.local_scrape --url https://example.com/some-article
    """
    import argparse

    ap = argparse.ArgumentParser(prog="local_scrape", description="本地 HTTP 抓取测试（httpx + trafilatura）")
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

    # 打印关键信息，便于快速验证
    print(f"标题: {doc.title or '-'}")
    print(f"发布时间: {doc.published_at or '-'}")
    preview = (doc.markdown or doc.html or "").strip()
    preview = preview[:500] + ("..." if len(preview) > 500 else "")
    print(f"正文预览: {preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
