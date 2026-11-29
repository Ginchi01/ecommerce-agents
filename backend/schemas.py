# -*- coding: utf-8 -*-
"""请求数据模型。"""
from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)


class ConversationRequest(BaseModel):
    account_id: int
    agent_type: str = Field(..., pattern="^(cs|guide|analytics)$")
    title: str | None = None


class MessageRequest(BaseModel):
    conversation_id: str
    content: str = Field(..., min_length=1)


class FeedbackRequest(BaseModel):
    feedback: str = Field(..., pattern="^(up|down)$")


class BadcaseDecisionRequest(BaseModel):
    status: str = Field(..., pattern="^(confirmed|rejected)$")
    failure_type: str | None = Field(None, pattern="^(NO_TOOL_CALL|BAD_ARGS|WRONG_TOOL|MISS_INTENT|REFUSAL_MISS|OTHER)$")


class PromoteRequest(BaseModel):
    expect: str = Field(..., min_length=1)
    category: str = Field(..., pattern="^(intent_classify|colloquial|refusal|multi_step)$")
    channel: str | None = Field(None, pattern="^(cs|analytics|react)$")


class PolicyVersionRequest(BaseModel):
    kind: str = Field(..., pattern="^(prompt|tool_desc|routing)$")
    version: str = Field(..., min_length=1)
    content: str = Field(..., min_length=1)
    note: str | None = None


class CreateTenantRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    quota_tokens: int = Field(0, ge=0)
