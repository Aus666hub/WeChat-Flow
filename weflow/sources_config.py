from __future__ import annotations

"""
外置来源配置（YAML）：
- 支持分组与权重、连接器定义（rss/newsapi等）、域名级权威度白名单。
"""

from typing import Dict, Any, Tuple
import os
import yaml


def load_sources_yaml(path: str) -> Tuple[Dict[str, Any], Dict[str, float]]:
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    # domain 权威度
    auth_by_domain = {}
    for d, w in (data.get("authority_by_domain") or {}).items():
        try:
            auth_by_domain[str(d).lower()] = float(w)
        except Exception:
            continue
    return data, auth_by_domain

