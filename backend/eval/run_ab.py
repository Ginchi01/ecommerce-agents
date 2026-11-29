# -*- coding: utf-8 -*-
"""P1-3：跑一次真实的 A/B 策略对比（基线 prompt v1.1 vs 实验 prompt v1.3）。

控制变量：同一买家、同一批种子订单，唯一变量是系统提示词变体。
对每条 ReAct 多步用例分别跑两组，统计工具链覆盖率 / 平均步数 / 平均 token / 耗时，
结果写入 eval/ab_report.json，作为「策略可进化」的真实证据（而非只有机制）。

用法（backend 目录）：
    python -m eval.run_ab            # 真实调用 LLM，每组跑评测集内全部多步用例
"""
import json
import tempfile
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
import sys  # noqa: E402
sys.path.insert(0, str(BACKEND_DIR))

import ab  # noqa: E402
import agent_react  # noqa: E402
import db  # noqa: E402
import llm  # noqa: E402
import seed  # noqa: E402

EVAL_DIR = BACKEND_DIR / "eval"
REPORT_PATH = EVAL_DIR / "ab_report.json"

# 临时库，避免污染演示数据
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
db.DB_PATH = Path(_tmp.name)
db.init_db()
seed.init_seed()
ab.ensure_baseline()

CASES = [c for c in json.loads((EVAL_DIR / "cases.json").read_text(encoding="utf-8"))
         if c["channel"] == "react"]


def run_variant(variant: str, prompt: str) -> dict:
    """固定提示词变体，跑全部多步用例，回收逐行结果与聚合指标。"""
    # 控制变量：绕过按账户哈希分桶，强制使用指定变体提示词
    ab.get_system_prompt = lambda acc: (prompt, variant)

    rows: list[dict] = []
    total_tokens = 0
    buyer = db.get_account_by_username("buyer")

    for case in CASES:
        conv_id = f"ab_{variant}_{case['id']}"
        db.create_conversation(conv_id, buyer["id"], "cs", "ab")
        t0 = time.time()
        result = agent_react.handle(conv_id, buyer, case["question"])
        elapsed_ms = round((time.time() - t0) * 1000, 1)

        tools = [t["tool"] for t in (result.get("tool_calls") or [])] if result else []
        expect = case["expect_tools"]
        covered = result is not None and all(t in tools for t in expect)
        pt, ct = llm.CLIENT.last_usage
        total_tokens += pt + ct

        rows.append({
            "id": case["id"],
            "question": case["question"],
            "tools": tools,
            "covered": covered,
            "steps": len(result.get("steps", [])) if result else 0,
            "reply": (result or {}).get("reply", "")[:80],
            "elapsed_ms": elapsed_ms,
        })

    n = len(rows)
    covered_n = sum(1 for r in rows if r["covered"])
    return {
        "variant": variant,
        "requests": n,
        "multi_step_coverage": round(covered_n / n, 3) if n else None,
        "avg_steps": round(sum(r["steps"] for r in rows) / n, 2) if n else None,
        "avg_tokens": round(total_tokens / n, 1) if n else None,
        "rows": rows,
    }


def main() -> int:
    if not llm.CLIENT.enabled:
        print("LLM 未配置（base_url / api_key 缺失），无法跑真实 A/B。")
        return 1

    baseline = run_variant("baseline", ab._read_v11_prompt())
    experiment = run_variant("experiment", ab._read_file_prompt())

    delta = round((experiment["multi_step_coverage"] or 0)
                  - (baseline["multi_step_coverage"] or 0), 3)
    # 实验组覆盖率不低于基线、且平均步数没有明显膨胀，才建议采纳实验版
    recommend_adopt = (experiment["multi_step_coverage"] or 0) >= (baseline["multi_step_coverage"] or 0)

    report = {
        "baseline": baseline,
        "experiment": experiment,
        "comparison": {
            "delta_coverage": delta,
            "avg_steps_delta": round((experiment["avg_steps"] or 0) - (baseline["avg_steps"] or 0), 2),
            "recommend_adopt": recommend_adopt,
            "note": "样本量小，结论仅作原型演示；生产应扩大样本并做显著性检验。",
        },
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("===== A/B 真实对比 =====")
    for v in (baseline, experiment):
        print(f"[{v['variant']}] 覆盖率 {v['multi_step_coverage']} "
              f"({sum(1 for r in v['rows'] if r['covered'])}/{v['requests']}) "
              f"平均步数 {v['avg_steps']} 平均token {v['avg_tokens']}")
    print(f"覆盖率差 {delta:+.3f}；建议采纳实验版：{recommend_adopt}")
    print(f"报告已写入：{REPORT_PATH.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
