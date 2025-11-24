from __future__ import annotations

"""
简易正文抽取：
- 尽量不依赖重型库；优先用 BeautifulSoup 做启发式抽取。
- 规则：
  1) 移除 script/style/nav/footer/aside 等噪音节点
  2) 候选节点：article/main/section/div 中选“文本长度 + <p>数量”得分最高者
  3) 提取 <img> 的 src 作为图片列表（不做下载，仅抽取URL）

说明：
- 这是 MVP 版本，准确率足够做选题预览与生成提示。后续可切换 trafilatura/readability-lxml 提升质量。
"""

from dataclasses import dataclass
from typing import List, Optional

import requests
from bs4 import BeautifulSoup


@dataclass
class ExtractedArticle:
    """抽取后的结构化正文。"""

    url: str
    title: str
    text: str
    images: List[str]
    published_at: Optional[str] = None


def _make_session() -> requests.Session:
    s = requests.Session()
    # 默认不信任系统代理，避免公司代理影响抓取
    s.trust_env = False
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    return s


def extract_from_url(url: str, timeout: int = 20) -> ExtractedArticle:
    """从 URL 拉取并抽取正文。"""
    sess = _make_session()
    resp = sess.get(url, timeout=timeout)
    resp.raise_for_status()
    return extract_from_html(url, resp.text)


def extract_from_html(url: str, html: str) -> ExtractedArticle:
    """从 HTML 抽取正文与图片。"""
    soup = BeautifulSoup(html, "html.parser")

    # 1) 删除噪音节点
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "aside"]):
        tag.decompose()

    # 2) 候选集合
    candidates = []
    for name in ["article", "main", "section", "div"]:
        candidates.extend(soup.find_all(name))

    def score(node) -> int:
        # 文本长度 + 段落数量 * 50（偏好有段落结构的区域）
        text = node.get_text(separator=" ", strip=True)
        plen = len(node.find_all("p"))
        return len(text) + plen * 50

    best = None
    best_score = -1
    for node in candidates:
        sc = score(node)
        if sc > best_score:
            best = node
            best_score = sc

    body_text = ""
    images: List[str] = []
    if best is None:
        body_text = soup.get_text(separator=" ", strip=True)
        images = [img.get("src") for img in soup.find_all("img") if img.get("src")]
    else:
        body_text = best.get_text(separator="\n", strip=True)
        images = [img.get("src") for img in best.find_all("img") if img.get("src")]

    # 标题与时间（尽力而为）
    title = ""
    if soup.title and soup.title.string:
        title = soup.title.string.strip()
    ogt = soup.find("meta", attrs={"property": "og:title"})
    if ogt and ogt.get("content"):
        title = ogt.get("content").strip()

    published = None
    for sel in [
        ("meta", {"property": "article:published_time"}),
        ("meta", {"name": "pubdate"}),
        ("meta", {"name": "date"}),
        ("time", {}),
    ]:
        m = soup.find(sel[0], attrs=sel[1]) if sel[1] else soup.find(sel[0])
        if m:
            published = m.get("content") or m.get_text(strip=True)
            break

    return ExtractedArticle(url=url, title=title or url, text=body_text, images=images, published_at=published)

