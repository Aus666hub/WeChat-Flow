from __future__ import annotations

"""
基础合规模块：
- 提供简单的敏感表达替换与金融类免责声明注入。
- MVP 采用极简规则，后续可扩展为术语统一、替代表达库、风险评分等。
"""

from dataclasses import dataclass
from typing import List


DEFAULT_SENSITIVE = [
    "保本保收益",
    "内幕",
    "稳赚不赔",
    "最高回报",
]


DEFAULT_DISCLAIMER_FIN = (
    "本文仅供信息参考，不构成任何投资建议。市场有风险，投资需谨慎。"
)


@dataclass
class ComplianceResult:
    sensitive_hits: List[str]
    replaced_text: str
    disclaimer: str | None


def run_basic_checks(text: str, industry: str) -> ComplianceResult:
    """运行基础的合规检查：
    - 将命中的敏感词移除（MVP 简化处理，可改为替换建议）。
    - 若行业为金融，则添加标准免责声明。
    """
    hits: List[str] = []
    replaced = text
    for w in DEFAULT_SENSITIVE:
        if w in replaced:
            hits.append(w)
            replaced = replaced.replace(w, "")

    disclaimer = DEFAULT_DISCLAIMER_FIN if industry.lower() == "finance" or industry == "金融" else None
    return ComplianceResult(sensitive_hits=hits, replaced_text=replaced, disclaimer=disclaimer)
