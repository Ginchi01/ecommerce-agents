# -*- coding: utf-8 -*-
"""集中配置：业务阈值、安全、限流、缓存、LLM 容错、令牌有效期。

全部可被环境变量覆盖；未设置时使用本地演示默认值。
业务阈值不再硬编码在 .py 业务逻辑里（F6）。
"""
import os

from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name, "")
    return [x.strip() for x in raw.split(",") if x.strip()] or default


# ---------- 应用 ----------
APP_NAME = "电商三 Agent 工作台"
API_PREFIX = "/api/v1"

# ---------- 业务阈值（F6：从代码提到配置）----------
HIGH_VALUE_THRESHOLD = _float("CS_HIGH_VALUE_THRESHOLD", 3000)
RETURN_DAYS = _int("CS_RETURN_DAYS", 15)

# ---------- 安全：CORS 白名单（A4）----------
CORS_ORIGINS = _list(
    "CORS_ORIGINS",
    ["http://127.0.0.1:8002", "http://localhost:8002"],
)

# ---------- 安全：限流（A5）----------
RATE_LIMIT_MAX = _int("RATE_LIMIT_MAX", 20)
RATE_LIMIT_WINDOW_SEC = _int("RATE_LIMIT_WINDOW_SEC", 60)

# ---------- 缓存（D4）----------
ANSWER_CACHE_TTL_SEC = _int("ANSWER_CACHE_TTL_SEC", 600)

# ---------- LLM 容错（B5/G4）----------
LLM_TIMEOUT_CHAT = _int("LLM_TIMEOUT_CHAT", 60)
LLM_TIMEOUT_TOOLS = _int("LLM_TIMEOUT_TOOLS", 90)
LLM_TIMEOUT_POLISH = _int("LLM_TIMEOUT_POLISH", 5)  # 润色专用短超时：卡住就返回模板，不拖长主链路
LLM_MAX_RETRIES = _int("LLM_MAX_RETRIES", 1)
LLM_CIRCUIT_FAILS = _int("LLM_CIRCUIT_FAILS", 5)
LLM_CIRCUIT_COOLDOWN_SEC = _int("LLM_CIRCUIT_COOLDOWN_SEC", 30)

# ---------- 会话令牌（A1）----------
TOKEN_TTL_SEC = _int("TOKEN_TTL_SEC", 7 * 24 * 3600)

# ---------- L5-4 评测回归门禁 ----------
# 规则各分组最低通过率（0~1）；低于下限即判定回归，CI 阻止合并
EVAL_MIN_INTENT = _float("EVAL_MIN_INTENT", 0.60)
EVAL_MIN_COLLOQUIAL = _float("EVAL_MIN_COLLOQUIAL", 0.80)
EVAL_MIN_REFUSAL = _float("EVAL_MIN_REFUSAL", 0.75)
# 相对基线允许的劣化容差（如 0.05 = 允许比基线低 5 个百分点）
EVAL_GATE_TOLERANCE = _float("EVAL_GATE_TOLERANCE", 0.05)

# ---------- L5-3 模型档位与预算 ----------
# 轻量 / 重量两档模型；未单独配置时回落到主模型。本机仅本地 Ollama 时两档可指向同一模型。
LLM_MODEL_LIGHT = os.getenv("LLM_MODEL_LIGHT", "").strip() or None
LLM_MODEL_HEAVY = os.getenv("LLM_MODEL_HEAVY", "").strip() or None
# 单账户单日 token 上限（prompt+completion），0 表示不限；超限降级规则层。
# 默认开启一个宽松上限（约一次评测 20 万 tokens），避免预算功能写了却从不拦截；
# 演示/离线环境可设 0 关闭。
DAILY_TOKEN_BUDGET = _int("DAILY_TOKEN_BUDGET", 200_000)
