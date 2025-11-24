from __future__ import annotations

"""
微信字段长度限制工具：
- 标题：64 字以内（按字符数计，不按字节）。
- 摘要：120 字以内（按字符数计，不按字节）。

提供安全截断函数，避免在多字节字符（中文/emoji）场景下被一刀切导致乱码。
"""

from typing import Tuple


def _normalize_spaces(text: str) -> str:
    """规范化空白：将换行/制表等折叠为单个空格，并去掉首尾空白。"""
    # 将多种空白归一化为空格
    return " ".join((text or "").split()).strip()


def safe_truncate_chars(text: str, max_chars: int) -> str:
    """按字符数安全截断字符串（不拆分字符本身）。
    Python 的字符串迭代是按 Unicode 码位计数，足够满足“每个中文/英文/emoji 计作 1 个”的常见口径。
    """
    if not text:
        return ""
    t = _normalize_spaces(text)
    if len(t) <= max_chars:
        return t
    return t[:max_chars]


def safe_truncate_bytes(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节数安全截断。
    通过逐步缩短字节数组，保证不截断半个字符。
    """
    if not text:
        return ""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    cut = data[:max_bytes]
    while True:
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]


def enforce_wechat_title_digest(title: str, summary: str) -> Tuple[str, str]:
    """按微信规则返回（标题64字、摘要120字）截断后的结果，
    并附加保守的字节上限（标题≤128字节，摘要≤240字节），兼容后台可能的字节校验。
    """
    t = safe_truncate_chars(title or "", 64)
    d = safe_truncate_chars(summary or "", 120)
    t = safe_truncate_bytes(t, 128)
    d = safe_truncate_bytes(d, 240)
    return t, d
