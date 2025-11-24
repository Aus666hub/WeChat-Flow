from __future__ import annotations

"""
文本工具：标题人性化处理。
- 目标：避免将 URL 当作标题；去掉常见站点后缀；保证更可读的简体中文/自然语言标题。
"""

import re
from urllib.parse import urlparse, unquote
import codecs


_SUFFIXES = [
    r"\s*[-|]\s*36氪$",
    r"\s*[-|]\s*36Kr$",
    r"\s*[-|]\s*爱范儿$",
    r"\s*[-|]\s*ifanr$",
    r"\s*[-|]\s*快讯$",
]


def _strip_suffixes(title: str) -> str:
    t = title.strip()
    for pat in _SUFFIXES:
        t = re.sub(pat, "", t, flags=re.IGNORECASE)
    return t.strip()


def _title_from_url(url: str) -> str:
    try:
        p = urlparse(url)
        segment = p.path.rstrip("/").split("/")[-1]
        if not segment:
            segment = p.netloc
        segment = unquote(segment)
        # 替换连字符/下划线为空格
        segment = re.sub(r"[-_]+", " ", segment)
        return segment.strip() or url
    except Exception:
        return url


def humanize_title(title: str | None, url: str) -> str:
    """根据候选标题与URL生成更可读的标题：
    - 若标题为空或看起来像URL，则从URL路径推断一个标题。
    - 去除常见站点后缀（如“ - 36氪”、“ | 爱范儿”）。
    """
    if title and not title.strip().lower().startswith("http"):
        t = _strip_suffixes(title)
        return t if len(t) >= 2 else _title_from_url(url)
    return _title_from_url(url)


def maybe_unescape_unicode_escapes(text: str) -> str:
    r"""当文本中出现大量类似 \uXXXX 的转义时，尝试还原为真实中文。
    - 仅在检测到模式时启用，失败则返回原文。
    """
    if not text or "\\u" not in text:
        return text
    try:
        # codecs.decode 处理 \uXXXX → 实际字符
        unesc = codecs.decode(text, "unicode_escape")
        # 简单启发：若还原后包含中文，认为成功
        if any('\u4e00' <= ch <= '\u9fff' for ch in unesc):
            return unesc
        return text
    except Exception:
        return text
