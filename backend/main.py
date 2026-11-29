# -*- coding: utf-8 -*-
"""电商三 Agent 工作台 FastAPI 入口：客服 / 导购 / 数据分析。

启动方式（在 backend 目录下）：
    python -m uvicorn main:app --host 127.0.0.1 --port 8002
浏览器打开 http://127.0.0.1:8002
"""
import time
from collections import defaultdict
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

import ab
import agent_analytics
import agent_cs
import agent_guide
import config
import db
import feedback_loop
import logging_utils
import metrics
import routing
import seed
import security
import tracing
from schemas import (BadcaseDecisionRequest, ConversationRequest, CreateTenantRequest,
                     FeedbackRequest, LoginRequest, MessageRequest, PolicyVersionRequest,
                     PromoteRequest)

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "frontend"

db.init_db()
seed.init_seed()
ab.ensure_baseline()

app = FastAPI(title=config.APP_NAME, version="1.1.0")

# A4：CORS 白名单（不再全开）
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["Authorization", "Content-Type"],
)

AGENT_HANDLERS = {
    "cs": agent_cs.handle,
    "guide": agent_guide.handle,
    "analytics": agent_analytics.handle,
}

# ---------- 限流（A5）：进程内滑动窗口，按 账户/IP 维度 ----------
_rate_hits: dict[str, list[float]] = defaultdict(list)


def _rate_limit(key: str) -> None:
    now = time.time()
    window = config.RATE_LIMIT_WINDOW_SEC
    hits = [t for t in _rate_hits[key] if now - t < window]
    if len(hits) >= config.RATE_LIMIT_MAX:
        raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试")
    hits.append(now)
    _rate_hits[key] = hits


# ---------- 中间件：request_id + 指标 + 结构化日志 ----------
@app.middleware("http")
async def observability(request: Request, call_next):
    rid = tracing.start_trace()
    metrics.record_request()
    start = time.time()
    try:
        response = await call_next(request)
        tracing.store_current()
        metrics.record_error() if response.status_code >= 500 else None
        logging_utils.info("http_request", method=request.method, path=request.url.path,
                           status=response.status_code,
                           elapsed_ms=round((time.time() - start) * 1000, 1))
        response.headers["X-Request-Id"] = rid
        return response
    except Exception:
        metrics.record_error()
        logging_utils.error("http_request_error", path=request.url.path)
        raise


# ---------- 鉴权依赖（A1）----------
def get_current_account(authorization: str | None = Header(default=None)) -> dict:
    account = security.auth_account(authorization)
    if not account:
        raise HTTPException(status_code=401, detail="未登录或登录已过期，请重新登录")
    # 租户停用/不存在时拒绝登录态继续访问，避免停用租户残留令牌访问业务数据
    tenant = db.get_tenant(account.get("tenant_id", 1))
    if not tenant or tenant.get("status") == "disabled":
        raise HTTPException(status_code=403, detail="租户已停用或不存在")
    return account


def _is_admin(account: dict) -> bool:
    return account.get("level") == "管理员"


# ---------- 健康检查（B6）----------
@app.get("/healthz")
def healthz():
    return {"status": "ok", "uptime": metrics.snapshot()["uptime_sec"]}


# ---------- 指标（C2/G5）----------
@app.get("/metrics")
def metrics_endpoint():
    return metrics.snapshot()


# ---------- 链路 trace 回看（P 可选：内存环形缓存）----------
@app.get(f"{config.API_PREFIX}/traces")
def traces(limit: int = 20, account=Depends(get_current_account)):
    return {"traces": tracing.recent_traces(limit)}


# ---------- 身份（免登录）----------
@app.post(f"{config.API_PREFIX}/login")
def login(body: LoginRequest):
    account = db.get_account_by_username(body.username)
    if not account:
        raise HTTPException(status_code=400, detail="账号不存在")
    token = security.issue_token(account["id"])
    db.add_audit(account["id"], account.get("tenant_id", 1), "login")
    return {**account, "token": token}


@app.get(f"{config.API_PREFIX}/accounts")
def accounts():
    return {"accounts": [dict(a) for a in db.list_accounts()]}


# ---------- 会话（受保护）----------
@app.get(f"{config.API_PREFIX}/conversations")
def conversations(account=Depends(get_current_account), agent_type: str = None):
    _rate_limit(f"u{account['id']}")
    tid = account.get("tenant_id", 1)
    return {"conversations": db.list_conversations(account["id"], agent_type, tid)}


@app.post(f"{config.API_PREFIX}/conversations")
def create_conversation(body: ConversationRequest, account=Depends(get_current_account)):
    import uuid
    if body.account_id != account["id"]:
        raise HTTPException(status_code=403, detail="不能为其他账号创建会话")
    conv_id = uuid.uuid4().hex[:12]
    db.create_conversation(conv_id, account["id"], body.agent_type, body.title or "新咨询")
    return {"conversation_id": conv_id, "agent_type": body.agent_type}


@app.get(config.API_PREFIX + "/conversations/{conv_id}/messages")
def messages(conv_id: str, account=Depends(get_current_account)):
    tid = account.get("tenant_id", 1)
    conv = db.get_conversation(conv_id, tid)
    # 不存在与跨租户/越权统一返回 404，避免泄露会话是否存在
    if not conv or conv["user_id"] != account["id"]:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")
    return {"messages": db.list_messages(conv_id, tid)}


@app.post(f"{config.API_PREFIX}/messages")
def post_message(body: MessageRequest, account=Depends(get_current_account)):
    _rate_limit(f"u{account['id']}")
    tid = account.get("tenant_id", 1)
    conv = db.get_conversation(body.conversation_id, tid)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    if conv["user_id"] != account["id"]:  # A3 会话级越权校验
        raise HTTPException(status_code=404, detail="无权访问该会话")
    handler = AGENT_HANDLERS.get(conv["agent_type"])
    if not handler:
        raise HTTPException(status_code=400, detail="未知 Agent 类型")

    # A2 注入防护：命中指令注入特征时不交给 LLM，降级规则兜底并标记
    flagged = security.detect_injection(body.content)
    result = handler(body.conversation_id, account, body.content,
                     injection_flagged=flagged) if _accepts_flag(handler) \
        else handler(body.conversation_id, account, body.content)
    if flagged:
        result["injection_flagged"] = True
        logging_utils.warn("prompt_injection_blocked", account_id=account["id"])
    metrics.record_intent(result.get("intent") or "unknown")
    db.add_audit(account["id"], account.get("tenant_id", 1), "message",
                 question=body.content, intent=result.get("intent"),
                 variant=result.get("variant"),
                 meta={"injection": flagged, "agent_type": conv["agent_type"]})
    return result


@app.post(config.API_PREFIX + "/messages/{message_id}/feedback")
def feedback(message_id: int, body: FeedbackRequest, account=Depends(get_current_account)):
    tid = account.get("tenant_id", 1)
    msg = db.get_message(message_id, tid)
    if not msg:
        raise HTTPException(status_code=404, detail="消息不存在")
    conv = db.get_conversation(msg["conversation_id"], tid)
    if not conv or conv["user_id"] != account["id"]:
        raise HTTPException(status_code=404, detail="无权访问该消息")
    db.set_feedback(message_id, body.feedback)
    # 点踩通常挂在助手消息上：原始问题取同会话上一条用户消息，助手回复存 reply
    if msg.get("role") == "assistant":
        user_msg = db.get_last_user_message(msg["conversation_id"])
        question = user_msg["content"] if user_msg else msg["content"]
        reply = msg["content"]
        intent = msg.get("intent")
    else:
        question, reply, intent = msg["content"], "", msg.get("intent")
    # E5 / L5-1：负反馈沉淀进 badcase 池，并初判失败类型供人工复核
    if body.feedback == "down":
        tool_calls = msg.get("tool_calls") or []
        failure_type = "NO_TOOL_CALL" if intent == "react" and not tool_calls else "MISS_INTENT"
        db.add_badcase(message_id, account["id"], question, reply, intent,
                       failure_type=failure_type)
    db.add_audit(account["id"], account.get("tenant_id", 1), "feedback",
                 question=question, intent=intent,
                 meta={"feedback": body.feedback, "message_id": message_id})
    return {"ok": True}


# ---------- L5-1 负反馈闭环：复核 / 聚类 / 提升入评测集 ----------
@app.get(f"{config.API_PREFIX}/badcases")
def badcase_list(status: str = None, cluster: bool = False,
                 account=Depends(get_current_account)):
    tid = account.get("tenant_id", 1)
    # 普通会员只看自己的负反馈；管理员看本租户全部
    account_id = None if _is_admin(account) else account["id"]
    items = db.list_badcase(status=status, account_id=account_id, tenant_id=tid)
    if cluster:
        return {"groups": feedback_loop.cluster_badcases(items)}
    return {"badcases": items}


@app.post(config.API_PREFIX + "/badcases/{badcase_id}/decide")
def badcase_decide(badcase_id: int, body: BadcaseDecisionRequest,
                   account=Depends(get_current_account)):
    ok = db.decide_badcase(badcase_id, body.status, account["username"],
                           failure_type=body.failure_type)
    if not ok:
        raise HTTPException(status_code=404, detail="badcase 不存在")
    return {"ok": True, "status": body.status}


@app.post(config.API_PREFIX + "/badcases/{badcase_id}/promote")
def badcase_promote(badcase_id: int, body: PromoteRequest,
                    account=Depends(get_current_account)):
    tid = account.get("tenant_id", 1)
    items = {b["id"]: b for b in db.list_badcase(limit=1000, tenant_id=tid)}
    badcase = items.get(badcase_id)
    if not badcase:
        raise HTTPException(status_code=404, detail="badcase 不存在")
    try:
        case = feedback_loop.promote(badcase, body.expect, body.category,
                                     account["username"], channel=body.channel)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.add_audit(account["id"], account.get("tenant_id", 1), "promote_badcase",
                 badcase["question"], badcase.get("intent"), meta={"case_id": case["id"]})
    return {"ok": True, "case": case}


# ---------- L5-2 策略版本化与 A/B ----------
@app.get(f"{config.API_PREFIX}/experiments")
def experiments(account=Depends(get_current_account)):
    return {"versions": db.list_policy_versions(), "compare": ab.compare(),
            "offline_report": ab.last_offline_report()}


@app.post(f"{config.API_PREFIX}/experiments")
def experiment_create(body: PolicyVersionRequest, account=Depends(get_current_account)):
    vid = db.add_policy_version(body.kind, body.version, body.content,
                                status="experiment", note=body.note)
    db.add_audit(account["id"], account.get("tenant_id", 1), "create_experiment",
                 meta={"version_id": vid, "kind": body.kind})
    return {"ok": True, "version_id": vid}


@app.post(f"{config.API_PREFIX}/experiments/{{version_id}}/adopt")
def experiment_adopt(version_id: int, account=Depends(get_current_account)):
    if not ab.adopt(version_id):
        raise HTTPException(status_code=404, detail="版本不存在")
    db.add_audit(account["id"], account.get("tenant_id", 1), "adopt_experiment",
                 meta={"version_id": version_id})
    return {"ok": True, "status": "accepted"}


@app.post(f"{config.API_PREFIX}/experiments/{{version_id}}/rollback")
def experiment_rollback(version_id: int, account=Depends(get_current_account)):
    if not ab.rollback(version_id):
        raise HTTPException(status_code=404, detail="版本不存在")
    db.add_audit(account["id"], account.get("tenant_id", 1), "rollback_experiment",
                 meta={"version_id": version_id})
    return {"ok": True, "status": "rolled_back"}


# ---------- L5-3 模型档位与预算 ----------
@app.get(f"{config.API_PREFIX}/budget")
def budget(account=Depends(get_current_account)):
    return {"budget": routing.remaining_budget(account["id"])}


# ---------- L5-5 多租户与审计 ----------
@app.get(f"{config.API_PREFIX}/tenants")
def tenants(account=Depends(get_current_account)):
    return {"tenants": db.list_tenants()}


@app.post(f"{config.API_PREFIX}/tenants")
def create_tenant(body: CreateTenantRequest, account=Depends(get_current_account)):
    if not _is_admin(account):
        raise HTTPException(status_code=403, detail="仅管理员可创建租户")
    tid = db.create_tenant(body.name, body.quota_tokens)
    db.add_audit(account["id"], account.get("tenant_id", 1), "create_tenant",
                 meta={"tenant_id": tid, "name": body.name})
    return {"ok": True, "tenant_id": tid}


@app.get(f"{config.API_PREFIX}/audit")
def audit(limit: int = 100, account=Depends(get_current_account)):
    return {"audit": db.list_audit(limit=limit, tenant_id=account.get("tenant_id", 1))}


# ---------- 商品（受保护）----------
@app.get(f"{config.API_PREFIX}/products")
def products(keyword: str = None, category: str = None, account=Depends(get_current_account)):
    return {"products": db.list_products(category=category, keyword=keyword)}


@app.get(f"{config.API_PREFIX}/categories")
def categories(account=Depends(get_current_account)):
    return {"categories": db.categories()}


# ---------- 工单（客服运营，受保护）----------
@app.get(f"{config.API_PREFIX}/tickets")
def tickets(status: str = None, account=Depends(get_current_account)):
    return {"tickets": db.list_tickets(status, tenant_id=account.get("tenant_id", 1))}


@app.put(config.API_PREFIX + "/tickets/{ticket_id}")
def ticket_update(ticket_id: int, status: str, assignee: str = None,
                  account=Depends(get_current_account)):
    db.update_ticket(ticket_id, status, assignee)
    return {"ok": True}


# ---------- 数据分析（受保护）----------
@app.get(f"{config.API_PREFIX}/analytics/dashboard")
def dashboard(account=Depends(get_current_account)):
    return agent_analytics.dashboard(account["id"])


@app.get(f"{config.API_PREFIX}/analytics/history")
def analytics_history(account=Depends(get_current_account)):
    return {"history": db.list_analytics_history(account["id"],
                                                 tenant_id=account.get("tenant_id", 1))}


def _accepts_flag(handler) -> bool:
    """判断 handler 是否支持 injection_flagged 关键字参数。"""
    import inspect
    return "injection_flagged" in inspect.signature(handler).parameters


# 静态前端托管
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
