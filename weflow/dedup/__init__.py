from __future__ import annotations

"""
去重与聚类（SimHash 简化实现）：
- 目的：将相似度很高的多源新闻归为同一主题簇，挑选代表文用于后续生成。
- 方法：
  1) 对文本（标题+正文片段）进行中文2-gram + 英文单词切分，计算 64-bit SimHash。
  2) 以海明距离阈值进行近邻合并（MVP 采用 O(n^2) 的简易聚类）。

说明：
- 每日候选规模不大（< 500）时，O(n^2) 足够；后续可换成分段桶或 LSH 提升性能。
"""

from dataclasses import dataclass
from typing import List, Tuple
import re


_re_word = re.compile(r"[A-Za-z0-9_]+")


def _cn_bigrams(text: str) -> List[str]:
    """将中文文本转为2-gram列表（简单启发式）。"""
    grams: List[str] = []
    buf = []
    for ch in text:
        # 仅收汉字与常见标点之外的中文字符
        if "\u4e00" <= ch <= "\u9fff":
            buf.append(ch)
        else:
            if len(buf) >= 2:
                grams += ["".join(buf[i:i+2]) for i in range(len(buf)-1)]
            buf = []
    if len(buf) >= 2:
        grams += ["".join(buf[i:i+2]) for i in range(len(buf)-1)]
    return grams


def _en_words(text: str) -> List[str]:
    return _re_word.findall(text.lower())


def _features(text: str) -> List[str]:
    return _en_words(text) + _cn_bigrams(text)


def simhash64(text: str) -> int:
    """计算64位SimHash。"""
    v = [0] * 64
    for f in _features(text):
        h = hash(f) & ((1 << 64) - 1)
        for i in range(64):
            v[i] += 1 if (h >> i) & 1 else -1
    out = 0
    for i in range(64):
        if v[i] >= 0:
            out |= (1 << i)
    return out


def hamming(a: int, b: int) -> int:
    x = a ^ b
    c = 0
    while x:
        x &= x - 1
        c += 1
    return c


@dataclass
class ClusterItem:
    source: str
    url: str
    title: str
    text: str
    simhash: int


@dataclass
class Cluster:
    cluster_id: int
    items: List[ClusterItem]

    def representative(self) -> ClusterItem:
        # 选文本长度最长者为代表文
        return max(self.items, key=lambda x: len(x.text) if x.text else 0)


def build_clusters(items: List[Tuple[str, str, str, str]], *, threshold: int = 8) -> List[Cluster]:
    """基于SimHash的简易聚类。
    入参 items: List[(source, url, title, text)]
    返回 List[Cluster]。
    """
    citems: List[ClusterItem] = []
    for src, url, title, text in items:
        s = simhash64((title or "") + "\n" + (text or ""))
        citems.append(ClusterItem(source=src, url=url, title=title or url, text=text or "", simhash=s))

    clusters: List[Cluster] = []
    used = [False] * len(citems)
    cid = 1
    for i in range(len(citems)):
        if used[i]:
            continue
        base = citems[i]
        group = [base]
        used[i] = True
        for j in range(i + 1, len(citems)):
            if used[j]:
                continue
            if hamming(base.simhash, citems[j].simhash) <= threshold:
                group.append(citems[j])
                used[j] = True
        clusters.append(Cluster(cluster_id=cid, items=group))
        cid += 1
    return clusters

