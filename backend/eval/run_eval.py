# -*- coding: utf-8 -*-
"""离线评测集：规则层意图/模板命中 + 可选的 ReAct 多步工具链覆盖。

分组口径（诚实标注，避免名不副实）：
    intent_classify —— 客服规则层意图分类是否命中
    colloquial      —— 口语化 / 省略指代表达下的意图识别
    refusal         —— 分析侧口径外问题是否正确拒答 / 命中模板
    multi_step      —— ReAct 真实链路的工具链覆盖（依赖真实 LLM，默认跳过）

规则通道不依赖 LLM，可离线跑 CI；multi_step 通道每次 5–15 秒，需 Ollama 可用，
通过环境变量 RUN_SLOW=1 开启。

L5-4 回归门禁：
    python -m eval.run_eval                 # 跑评测，写 eval/last_report.json
    python -m eval.run_eval --save-baseline# 把当前结果存为 eval/baseline.json 基线
    python -m eval.run_eval --gate          # 门禁：低于下限或比基线劣化超容差则退出码 1
"""
import argparse
import datetime
import json
import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
import db  # noqa: E402
import llm  # noqa: E402
import nlu  # noqa: E402
import nl2sql  # noqa: E402
import seed  # noqa: E402

EVAL_DIR = BACKEND_DIR / "eval"
REPORT_PATH = EVAL_DIR / "last_report.json"
BASELINE_PATH = EVAL_DIR / "baseline.json"

# 临时库，避免污染演示数据
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
db.DB_PATH = Path(_tmp.name)
db.init_db()
seed.init_seed()

CASES = json.loads((EVAL_DIR / "cases.json").read_text(encoding="utf-8"))
# L5-1：合并负反馈闭环提升进 extra_cases.json 的线上用例
_extra_path = EVAL_DIR / "extra_cases.json"
if _extra_path.exists():
    CASES += json.loads(_extra_path.read_text(encoding="utf-8"))

GROUP_MIN = {
    "intent_classify": config.EVAL_MIN_INTENT,
    "colloquial": config.EVAL_MIN_COLLOQUIAL,
    "refusal": config.EVAL_MIN_REFUSAL,
}


def _rule_actual(case: dict) -> str:
    if case["channel"] == "cs":
        return nlu.parse(case["question"])["intent"]
    return nl2sql.run(case["question"])["intent"]


def _failure_type(case: dict, actual: str) -> str:
    if case["expect"] == "unknown" and actual != "unknown":
        return "REFUSAL_MISS"
    return "MISS_INTENT"


def _react_case(case: dict, user: dict) -> tuple[bool, list[str], str]:
    """ReAct 通道：比较工具链是否覆盖必要工具；返回 (是否通过, 实际工具, 失败归因)。"""
    import agent_react

    conv_id = f"eval_{case['id']}"
    db.create_conversation(conv_id, user["id"], "cs", "eval")
    result = agent_react.handle(conv_id, user, case["question"])
    if result is None:
        return False, [], "NO_TOOL_CALL"
    actual = [t["tool"] for t in (result.get("tool_calls") or [])]
    if not actual:
        return False, [], "NO_TOOL_CALL"
    expect = case["expect_tools"]
    ok = all(t in actual for t in expect)
    return ok, actual, "WRONG_TOOL" if not ok else "OK"


def build_report(run_slow: bool) -> dict:
    groups: dict[str, dict] = {g: {"total": 0, "pass": 0} for g in GROUP_MIN}
    groups["multi_step"] = {"total": 0, "pass": 0}
    failures: list[dict] = []
    react_results: list[dict] = []

    # ---------- 规则通道 ----------
    for case in CASES:
        if case["channel"] == "react":
            continue
        actual = _rule_actual(case)
        ok = actual == case["expect"]
        g = case["category"]
        groups[g]["total"] += 1
        groups[g]["pass"] += int(ok)
        if not ok:
            failures.append({
                "id": case["id"], "category": g, "expect": case["expect"],
                "actual": actual, "question": case["question"],
                "failure_type": _failure_type(case, actual),
            })

    # ---------- ReAct 多步通道（慢，默认跳过）----------
    react_ran = run_slow and llm.CLIENT.enabled
    react_cases = [c for c in CASES if c["channel"] == "react"]
    if react_ran:
        buyer = db.get_account_by_username("buyer")
        for case in react_cases:
            ok, actual, reason = _react_case(case, buyer)
            groups["multi_step"]["total"] += 1
            groups["multi_step"]["pass"] += int(ok)
            react_results.append({"id": case["id"], "ok": ok, "actual": actual, "reason": reason})
            if not ok:
                failures.append({
                    "id": case["id"], "category": "multi_step",
                    "expect": case["expect_tools"], "actual": actual,
                    "question": case["question"], "failure_type": reason,
                })
    else:
        groups["multi_step"]["total"] = len(react_cases)

    def _rate(g: dict, ran: bool = True) -> float | None:
        if not ran or not g["total"]:
            return None
        return round(g["pass"] / g["total"] * 100, 1)

    report = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "react_ran": react_ran,
        "groups": {g: {"total": v["total"], "pass": v["pass"],
                        "rate": _rate(v, ran=(g != "multi_step" or react_ran))}
                   for g, v in groups.items()},
        "failures": failures,
        "react_cases": react_results,
    }
    return report


def _print_report(report: dict) -> None:
    labels = {"intent_classify": "意图分类准确率", "colloquial": "口语化表达识别率",
              "refusal": "拒答正确率", "multi_step": "多步工具链覆盖率"}
    print("\n===== 评测结果 =====")
    for g, v in report["groups"].items():
        # 慢用例未运行时，multi_step 不在此打印 0/3，统一由下方跳过说明输出，避免重复行
        if g == "multi_step" and not report["react_ran"]:
            continue
        rate = "—" if v["rate"] is None else f"{v['rate']}%"
        print(f"{labels[g]}：{rate}（{v['pass']}/{v['total']}）")
    if not report["react_ran"]:
        print("多步工具链覆盖率：—（慢用例未运行；设 RUN_SLOW=1 并连接可用 LLM 后统计）")
    if report["failures"]:
        print("\n失败明细：")
        for f in report["failures"]:
            print(f"  [{f['failure_type']}] #{f['id']:02d} ({f['category']}) "
                  f"期望={f['expect']} 实际={f['actual']}  {f['question']}")
    print("说明：前三项度量规则层的意图/模板命中，不代表 LLM 工具选择与多步推理能力。")


def _gate_check(report: dict, baseline: dict | None) -> list[str]:
    """返回未通过的门禁原因列表；空列表表示通过。"""
    problems: list[str] = []
    base_groups = (baseline or {}).get("groups", {})
    for g, minimum in GROUP_MIN.items():
        v = report["groups"][g]
        if not v["total"]:
            continue
        rate = (v["rate"] or 0) / 100
        if rate < minimum:
            problems.append(f"{g} 通过率 {v['rate']}% 低于下限 {minimum * 100:.0f}%")
        base = base_groups.get(g)
        if base and base.get("rate") is not None:
            base_rate = base["rate"] / 100
            if rate < base_rate - config.EVAL_GATE_TOLERANCE:
                problems.append(f"{g} 比基线 {base['rate']}% 劣化超过 "
                                f"{config.EVAL_GATE_TOLERANCE * 100:.0f} 个百分点")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="电商 Agent 离线评测与回归门禁")
    parser.add_argument("--save-baseline", action="store_true", help="把当前报告存为基线")
    parser.add_argument("--gate", action="store_true", help="门禁模式：劣化超阈值则退出码 1")
    args = parser.parse_args()

    run_slow = os.getenv("RUN_SLOW", "0") == "1"
    report = build_report(run_slow)
    _print_report(report)

    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.save_baseline:
        BASELINE_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n基线已保存：{BASELINE_PATH.name}")

    if args.gate:
        baseline = None
        if BASELINE_PATH.exists():
            baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
        problems = _gate_check(report, baseline)
        if problems:
            print("\n门禁未通过：")
            for p in problems:
                print(f"  ✗ {p}")
            return 1
        print("\n门禁通过：规则分组未低于下限，也未比基线劣化超容差。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
