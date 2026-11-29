# -*- coding: utf-8 -*-
"""问题指纹答案缓存（D4）：相同问题在 TTL 内直接复用结果，降低 LLM/DB 成本与延迟。

原型用进程内字典；生产可换 Redis。缓存键 = 作用域(agent) + 归一化问题的指纹。
"""
import hashlib
import time

import config

_STORE: dict[str, tuple[float, dict]] = {}


def _key(scope: str, question: str) -> str:
    norm = " ".join(question.strip().lower().split())
    return f"{scope}:{hashlib.md5(norm.encode('utf-8')).hexdigest()}"


def get(scope: str, question: str) -> dict | None:
    item = _STORE.get(_key(scope, question))
    if not item:
        return None
    expire, payload = item
    if time.time() > expire:
        _STORE.pop(_key(scope, question), None)
        return None
    return payload


def set_(scope: str, question: str, payload: dict) -> None:
    _STORE[_key(scope, question)] = (
        time.time() + config.ANSWER_CACHE_TTL_SEC, payload,
    )


def clear() -> None:
    _STORE.clear()
