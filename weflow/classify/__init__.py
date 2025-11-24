from __future__ import annotations

"""
规则分类与品牌相关度过滤：
- MVP：基于关键词的简易分类器（AI/金融/半导体/科技），并排除娱乐圈主题。
"""

from typing import Tuple


AI_KW = [
    "ai", "人工智能", "大模型", "llm", "chatgpt", "gpt", "生成式", "多模态",
    "深度学习", "推理", "训练", "transformer", "rag", "英伟达", "nvidia", "openai", "deepseek",
]
FIN_KW = [
    "财报", "营收", "净利润", "市值", "估值", "股价", "融资", "ipo", "并购", "回购", "分红",
    "收益率", "基金", "etf", "券商", "美股", "港股", "a股", "纳斯达克", "标普",
]
SEMI_KW = [
    "芯片", "半导体", "台积电", "晶圆", "制程", "光刻", "asml", "hbm", "risc-v", "arm",
]
ENT_MT = [
    "娱乐", "明星", "演员", "综艺", "偶像", "演唱会", "八卦", "绯闻", "爱豆", "CP",
]


def _contains(text: str, kws: list[str]) -> int:
    t = text.lower()
    c = 0
    for w in kws:
        if w.lower() in t:
            c += 1
    return c


def classify_category(title: str, text: str) -> str:
    """返回类别：AI / 金融 / 半导体 / 科技（兜底）。"""
    doc = (title or "") + "\n" + (text or "")
    scores = {
        "AI": _contains(doc, AI_KW),
        "金融": _contains(doc, FIN_KW),
        "半导体": _contains(doc, SEMI_KW),
    }
    # 优先级：分数最高者；若都为0，则归为科技
    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] > 0 else "科技"


def looks_like_entertainment(title: str, text: str) -> bool:
    """若命中大量娱乐相关词，则判为娱乐向内容（用于过滤）。"""
    return _contains((title or "") + text, ENT_MT) >= 1

