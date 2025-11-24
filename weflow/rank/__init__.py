from __future__ import annotations

"""
热度评分（MVP）：
- 依据代表文与簇特征计算 0-100 分的热度分，以及 0-100 的风险分。
- 特征：velocity（簇大小）、authority（来源权威度）、brand_fit（品牌相关度）、
        recency（时效性，越新越高）、novelty（新颖度，越独特越高）、risk（风险）。
"""

from dataclasses import dataclass
from typing import List, Dict, Tuple
import math

from weflow.classify import classify_category, looks_like_entertainment


# 简易来源权威度表（0-1），可在后续迁移到配置
AUTHORITY_WEIGHTS: Dict[str, float] = {
    "ifanr": 0.8,
    "36kr": 0.85,
    "nvidia_newsroom": 0.95,
    "tsmc_news": 0.95,
    "cls": 0.8,
}


BRAND_KW = [
    "ai", "人工智能", "大模型", "llm", "生成式", "英伟达", "nvidia", "台积电", "tsmc",
    "芯片", "半导体", "gpu", "hbm", "risc-v", "arm", "苹果", "apple", "云计算", "算力",
]


def _norm01(x: float, lo: float, hi: float) -> float:
    if hi <= lo:
        return 0.0
    v = (x - lo) / (hi - lo)
    return max(0.0, min(1.0, v))


def _count_kw(text: str, kws: List[str]) -> int:
    t = text.lower()
    return sum(1 for k in kws if k.lower() in t)


@dataclass
class ClusterInfo:
    cluster_id: int
    title: str
    url: str
    sources: List[str]
    category: str
    recency_hours: float
    size: int
    text: str


@dataclass
class ScoreResult:
    hot: float
    risk: float
    breakdown: Dict[str, float]


def score_cluster(ci: ClusterInfo, *, max_size: int = 10, max_hours: int = 48) -> ScoreResult:
    """对单个簇进行评分（0-100）。"""
    # velocity：簇大小相对最大值
    velocity = _norm01(ci.size, 1, max_size)

    # authority：来源权威度取均值
    if ci.sources:
        auth_vals = [AUTHORITY_WEIGHTS.get(s, 0.6) for s in ci.sources]
        authority = sum(auth_vals) / len(auth_vals)
    else:
        authority = 0.6

    # brand_fit：品牌关键词命中 + 类别偏好
    brand = _count_kw(ci.title + "\n" + ci.text, BRAND_KW)
    brand_fit = min(1.0, brand / 4.0)
    if ci.category in ("AI", "半导体", "科技"):
        brand_fit = min(1.0, brand_fit + 0.2)

    # recency：越新越高
    recency = 1.0 - _norm01(ci.recency_hours, 0, max_hours)
    recency = max(0.0, recency)

    # novelty：簇越小越新颖（与 velocity 相反，起到平衡）
    novelty = 1.0 - _norm01(ci.size, 1, max_size)

    # risk：娱乐向判定 + 简易关键词（此处只用娱乐向）
    risk = 1.0 if looks_like_entertainment(ci.title, ci.text) else 0.0

    # 加权合成
    hot = (
        0.35 * velocity + 0.20 * authority + 0.20 * brand_fit + 0.15 * recency + 0.10 * novelty
    ) * 100.0 - 0.30 * (risk * 100.0)
    hot = max(0.0, min(100.0, hot))

    return ScoreResult(
        hot=hot,
        risk=risk * 100.0,
        breakdown={
            "velocity": velocity * 100,
            "authority": authority * 100,
            "brand_fit": brand_fit * 100,
            "recency": recency * 100,
            "novelty": novelty * 100,
        },
    )


def set_authority_weights(mapping: Dict[str, float]) -> None:
    """在运行期更新来源权威度表（可从 YAML domain 权重加载）。"""
    global AUTHORITY_WEIGHTS
    AUTHORITY_WEIGHTS.update({k.lower(): float(v) for k, v in (mapping or {}).items()})
