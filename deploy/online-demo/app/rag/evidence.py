"""哈希检索的回答前过滤。只对本地基线启用，调试接口仍返回原始候选。"""
from __future__ import annotations

import re
from typing import List

from app.core.models import ScoredChunk

# 功能词、通用问句和企业用语不能单独作为回答根据。
_GENERIC = re.compile(
    r"请问|请告诉我|我们|公司|员工|可以|是否|允许|需要|哪些|怎么|如何|什么|多少|几天|"
    r"为什么|一下|有关|关于|应该|能否|这个|那个|是|的|吗|呢|了"
)
_WORDS = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")


def _terms(query: str) -> set[str]:
    terms: set[str] = set()
    for word in _WORDS.findall(_GENERIC.sub(" ", query.lower())):
        if word.isascii():
            if len(word) >= 2:
                terms.add(word)
        else:
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms


def supported_hits(query: str, hits: List[ScoredChunk]) -> List[ScoredChunk]:
    """用关键词覆盖率剔除明显不相干的片段，不把相似度解释为正确概率。"""
    terms = _terms(query)
    if not terms:
        return []
    ranked = []
    for hit in hits:
        text = hit.chunk.text.strip().lower()
        if not text or text.startswith("#") and "\n" not in text:
            continue
        matches = sum(term in text for term in terms)
        coverage = matches / len(terms)
        # 短问题保留至少一个实词；长问题允许同义改写，但不能靠一个泛词命中。
        if matches and (coverage >= 0.30 or matches >= 3):
            ranked.append((coverage, hit))
    ranked.sort(key=lambda pair: -(pair[0] * 0.6 + pair[1].score * 0.4))
    return [hit for _, hit in ranked]
