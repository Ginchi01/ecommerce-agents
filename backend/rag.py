# -*- coding: utf-8 -*-
"""售后政策知识库 RAG：jieba 分词 + 词袋余弦 + 子串命中加权。"""
import json
import math
from pathlib import Path

import db

DATA_FILE = Path(__file__).resolve().parent / "data" / "seed_policies.json"

STOPWORDS = {
    "的", "了", "和", "是", "在", "我", "你", "他", "她", "吗", "呢", "啊", "吧",
    "怎么", "什么", "为什么", "如何", "可以", "一下", "这个", "那个", "我们", "你们",
    "他们", "请问", "麻烦", "想", "知道", "需要", "关于", "以及", "或者", "如果",
    "因为", "所以", "但是", "然后", "最后", "能", "有", "做", "去", "给", "把", "被",
    "让", "对", "从", "到", "为", "之", "其", "与", "及", "等", "多少", "几", "很",
    "太", "最", "还", "也", "都", "就", "又", "再", "公司", "有没有", "哪些", "哪里",
    "哪个", "怎样", "应该", "觉得", "看看", "一下", "一种", "这样", "那样", "时候",
    "东西", "自己", "大家", "一直", "已经", "还是", "除了", "通过", "经过", "咱们",
}

BUSINESS_WORDS = [
    "退货", "换货", "退款", "退换", "售后", "七天无理由", "十五天", "质量问题",
    "运费险", "运费", "发票", "价保", "签收", "投诉", "客服", "保修", "鉴定", "举证",
    "定制", "贴身", "鲜活", "数字化", "音像", "护理", "降价", "差价", "秒杀", "优惠券",
    "漏发", "发错", "破损", "验机", "激活", "赠品", "吊牌", "二次销售", "首重", "检测单",
]


def _tokenize(text: str) -> list[str]:
    import jieba
    tokens = []
    for word in jieba.lcut(text):
        word = word.strip()
        if not word or word in STOPWORDS or len(word) < 2:
            continue
        tokens.append(word)
    return tokens


def _business_in(text: str) -> list[str]:
    return [w for w in BUSINESS_WORDS if w and w in text]


def _build_vec(tokens: list[str]) -> dict[str, int]:
    vec: dict[str, int] = {}
    for t in tokens:
        vec[t] = vec.get(t, 0) + 1
    return vec


def _cosine(a: dict[str, int], b: dict[str, int]) -> float:
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def index_seed_policies() -> None:
    """把种子政策文档切分入库并建立词袋索引。"""
    if db.all_policy_chunks():
        return
    policies = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    for doc in policies:
        parts = [p.strip() for p in doc["content"].replace("；", "。").split("。") if p.strip()]
        for part in parts:
            tokens = _tokenize(part)
            for term in _business_in(part):
                if term not in tokens:
                    tokens.append(term)
            keywords = list(dict.fromkeys(tokens))
            db.add_policy_chunk(doc["title"], doc["category"], part,
                                ",".join(keywords), _build_vec(tokens))


def search(question: str, top_k: int = 5) -> list[dict]:
    query_tokens = _tokenize(question)
    query_vec = _build_vec(query_tokens)
    query_set = set(query_tokens)

    candidates = []
    for chunk in db.all_policy_chunks():
        base = _cosine(query_vec, chunk["token_vec"])
        chunk_kw = [k for k in chunk["keywords"].split(",") if k]
        hit = sum(0.06 for kw in chunk_kw if kw and kw in question)
        substring = sum(0.06 for qt in query_set if qt and qt in chunk["content"])
        substring = min(substring, 0.18)
        overlap = len(query_set & set(chunk_kw)) * 0.04
        score = round(min(base + hit + substring + overlap, 1.0), 4)
        if score > 0:
            candidates.append({
                "title": chunk["doc_title"],
                "category": chunk["category"],
                "content": chunk["content"],
                "score": score,
            })
    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates[:top_k]
