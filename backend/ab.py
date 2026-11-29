# -*- coding: utf-8 -*-
"""L5-2 策略版本化与 A/B 分流（原型骨架）。

机制闭环：
    · 策略（prompt / 工具描述 / 路由规则）登记到 policy_version 表，带版本与状态
      （baseline / experiment / accepted / rolled_back）。
    · 按 account_id 哈希稳定分流：同一账户始终落到同一变体，便于对比。
    · 每次请求记录命中变体，指标按变体聚合（成功率 / 平均步数 / token）。
    · 对比后可采纳（accepted）或回滚（rolled_back）；采纳时同其他实验变体回滚。

原型边界：本机仅一个本地模型，A/B 对比的是策略变体（如不同系统提示词），
不涉及多模型灰度；指标为进程内计数，生产应换 Redis / 指标服务。
"""
import hashlib
import json
from pathlib import Path

import db
import metrics

EXPERIMENT_KEY = "prompt_system"
PROMPT_FILE = Path(__file__).resolve().parent / "prompts" / "react_system.txt"
# v1.1 精简版基线（A/B 对照）：无强制查证条款，独立文件便于还原与对比
V11_FILE = Path(__file__).resolve().parent / "prompts" / "react_system_v11.txt"


def _read_file(prompt_file: Path) -> str:
    lines = [ln for ln in prompt_file.read_text(encoding="utf-8").splitlines()
             if not ln.strip().startswith("#")]
    return "\n".join(lines).strip()


def _read_file_prompt() -> str:
    return _read_file(PROMPT_FILE)


def _read_v11_prompt() -> str:
    return _read_file(V11_FILE)


def ensure_baseline() -> None:
    """启动时登记双版本：v1.1 精简版为基线，当前线上版为实验变体（已存在则不重复登记）。

    这样 50/50 分桶拿到的是两套真实提示词，可在多步覆盖率上做对照；
    任一版本已登记（含历史基线/实验）都不覆盖，避免重启重置实验状态。
    """
    existing = db.list_policy_versions(kind="prompt")
    if not any(v["status"] == "baseline" for v in existing):
        db.add_policy_version("prompt", "v1.1", _read_v11_prompt(),
                              status="baseline", note="精简版基线：无强制查证条款")
    if not any(v["status"] == "experiment" for v in existing):
        db.add_policy_version("prompt", "v1.3", _read_file_prompt(),
                              status="experiment", note="强查证 + 指代直查列表实验版")


def bucket_for(account_id: int, experiment_key: str = EXPERIMENT_KEY) -> int:
    """稳定哈希到 0/1 桶：0 = baseline，1 = experiment。"""
    digest = hashlib.md5(f"{account_id}:{experiment_key}".encode("utf-8")).hexdigest()
    return int(digest, 16) % 2


def assign(account: dict, experiment_key: str = EXPERIMENT_KEY) -> str:
    """返回账户本次命中的变体，并落分流记录。"""
    bucket = bucket_for(account["id"], experiment_key)
    variant = "experiment" if bucket == 1 else "baseline"
    db.record_assignment(account["id"], experiment_key, variant, bucket)
    return variant


def get_system_prompt(account: dict) -> tuple[str, str]:
    """按分流取系统提示词。返回 (prompt 内容, 变体名)。"""
    variant = assign(account)
    if variant == "experiment":
        exp = next((v for v in db.list_policy_versions("prompt")
                    if v["status"] == "experiment"), None)
        if exp:
            return exp["content"], variant
    base = db.get_active_policy("prompt")
    return (base["content"] if base else _read_file_prompt()), variant


def compare(experiment_key: str = EXPERIMENT_KEY) -> dict:
    """按变体聚合进程内指标，供 A/B 结论对比。"""
    snap = metrics.snapshot()["variants"]
    assignments = db.list_assignments(experiment_key)
    by_variant: dict[str, int] = {}
    for a in assignments:
        by_variant[a["variant"]] = by_variant.get(a["variant"], 0) + 1
    return {
        "experiment_key": experiment_key,
        "assigned": by_variant,
        "metrics": snap,
    }


def adopt(version_id: int) -> bool:
    """采纳某版本为 accepted；同 kind 其余实验变体回滚。"""
    version = next((v for v in db.list_policy_versions() if v["id"] == version_id), None)
    if not version:
        return False
    db.set_policy_version_status(version_id, "accepted")
    for v in db.list_policy_versions(kind=version["kind"]):
        if v["id"] != version_id and v["status"] == "experiment":
            db.set_policy_version_status(v["id"], "rolled_back")
    return True


def rollback(version_id: int) -> bool:
    return db.set_policy_version_status(version_id, "rolled_back")


def last_offline_report() -> dict | None:
    """读取最近一次离线 A/B 对比报告（eval/ab_report.json）；无报告则返回 None。

    离线脚本 eval/run_ab.py 跑完会落这份报告，接口据此展示「一次真实策略对比」的事实，
    而不仅是进程内、重启即清空的分桶计数。
    """
    path = Path(__file__).resolve().parent / "eval" / "ab_report.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
