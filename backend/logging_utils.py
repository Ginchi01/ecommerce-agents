# -*- coding: utf-8 -*-
"""结构化日志（C1）：JSON 行输出，request_id 贯穿一次请求的 LLM 与工具调用。"""
import contextvars
import json
import sys
import uuid

request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")


def new_request_id() -> str:
    rid = uuid.uuid4().hex[:12]
    request_id_ctx.set(rid)
    return rid


def get_request_id() -> str:
    return request_id_ctx.get()


def log(level: str, event: str, **fields) -> None:
    record = {"ts": _now(), "level": level, "event": event, "request_id": get_request_id()}
    record.update(fields)
    sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _now() -> str:
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def info(event: str, **fields) -> None:
    log("info", event, **fields)


def warn(event: str, **fields) -> None:
    log("warn", event, **fields)


def error(event: str, **fields) -> None:
    log("error", event, **fields)
