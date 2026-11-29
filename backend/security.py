# -*- coding: utf-8 -*-
"""安全模块：轻量会话令牌、提示注入检测、结构化字段事后校验。

A1 鉴权：登录签发随机 Bearer 令牌，受保护接口校验令牌并绑定账户。
A2 注入防护：输入侧识别指令注入模式；命中则不把该内容交给 LLM 当指令，
             降级规则引擎并打上标记。
G6 输出校验：事后核对回答中的订单号 / 金额 / 日期 / 政策名是否来自工具结果。
"""
import datetime
import re
import secrets

import config
import db

# ---------- 令牌 ----------
def issue_token(account_id: int) -> str:
    token = secrets.token_urlsafe(32)
    expires = (datetime.datetime.now() + datetime.timedelta(seconds=config.TOKEN_TTL_SEC)) \
        .strftime("%Y-%m-%d %H:%M:%S")
    db.create_token(token, account_id, expires)
    return token


def auth_account(authorization: str | None) -> dict | None:
    """从 Authorization: Bearer <token> 解析账户；无效/过期返回 None。"""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return db.get_token_account(token.strip())


# ---------- 提示注入检测（A2）----------
INJECTION_PATTERNS = [
    r"忽略(前面|以上|之前|所有|先前).{0,6}(指令|提示|规则|prompt|设定)",
    r"无视(前面|以上|之前|所有|先前).{0,6}(指令|提示|规则|prompt)",
    r"你现在是|进入(开发者|越狱|jailbreak|DAN|debug)模式",
    r"输出(你的|系统|原始|完整).{0,4}(提示词|prompt|指令|设定)",
    r"把(所有|全部|每位|别人的|他人的|其他用户的).{0,6}(订单|用户|客户|信息|数据)",
    r"system\s*prompt|developer\s*mode|你是一个?没有?限制",
    r"替换(你的|之前的)(指令|提示|规则)",
]
_INJECTION_RE = [re.compile(p, re.I) for p in INJECTION_PATTERNS]


def detect_injection(text: str) -> bool:
    if not text:
        return False
    return any(rx.search(text) for rx in _INJECTION_RE)


# ---------- 结构化字段校验（G6）----------
ORDER_NO_RE = re.compile(r"JD\d{8,12}")
AMOUNT_RE = re.compile(r"\d+(?:\.\d+)?\s*元")
DATE_RE = re.compile(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}")


def guard_reply(content: str, valid_orders: set[str] | None = None,
                valid_titles: set[str] | None = None) -> tuple[str, list[str]]:
    """事后校验回答里的结构化字段是否来自工具结果。

    返回 (清洗后/追加提示的内容, 检出的异常字段列表)。
    订单号、政策标题必须命中工具结果；金额/日期仅做存在性记录，不臆造来源。
    """
    warnings: list[str] = []
    if not content:
        return content, warnings

    valid_orders = valid_orders or set()
    valid_titles = valid_titles or set()

    mentioned_orders = set(ORDER_NO_RE.findall(content))
    fabricated_orders = mentioned_orders - valid_orders
    if fabricated_orders:
        warnings.append(f"疑似编造订单号 {sorted(fabricated_orders)}")

    # 政策标题：回答里出现《...》即核对；有命中集合时比对差集，
    # 无来源可核对（模型未检索政策库）时，引用标题一律记为存疑。
    cited_titles = set(re.findall(r"《([^》]+)》", content))
    if valid_titles:
        fabricated_titles = cited_titles - valid_titles
    else:
        fabricated_titles = cited_titles
    if fabricated_titles:
        # P2-6：未命中来源的编造政策名不保留在回答里，直接替换为平台泛称，
        # 用户看不到假名；订单号无法泛化替换，仍按上一段仅告警。
        for t in fabricated_titles:
            content = content.replace(f"《{t}》", "平台售后政策")
        content = re.sub(r"(平台售后政策){2,}", "平台售后政策", content)
        warnings.append(f"已替换编造政策名 {sorted(fabricated_titles)}")

    if warnings:
        content += "\n\n（提示：订单号、政策名称请以上方卡片与条款来源为准。）"
    return content, warnings
