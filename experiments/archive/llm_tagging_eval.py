"""LLM 打标链路验证 + gold 评测入口。

用法：
  python experiments/llm_tagging_eval.py                       # 自动：无 key 走离线
  AUDIT_LLM_API_KEY=xxx python experiments/llm_tagging_eval.py  # 真实模型
  python experiments/llm_tagging_eval.py --promote --threshold 0.90

产出：experiments/results/标签打标准确率评测.md
注意：离线模式用确定性启发式替身验证「链路 + 评测器」可跑通，
      报告里的分数不是真实模型准确率，不能据此判断模型好坏。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from cases.tagger import (DB_PATH, GOLD_SOURCES, MODEL_DIMENSIONS, PROMPT_VERSION,
                          NoCredentials, OpenAICompatibleLLM, ScriptedLLM,
                          TagPipeline, evaluate, promote)

RESULT = ROOT / "experiments" / "archive" / "results" / "标签打标准确率评测.md"


# --------------------------------------------------------------------------- #
# 离线替身：确定性生成"模型输出"，只用于验证链路
# --------------------------------------------------------------------------- #
_REGION_HINT = {"康美": "REG_GD", "银广夏": "REG_NX", "宁夏": "REG_NX", "北京": "REG_BJ"}


def offline_outputs(conn: sqlite3.Connection) -> dict:
    outputs = {}
    for case in conn.execute(
            "SELECT id,party,case_summary,scheme FROM case_record ORDER BY id"):
        violations = " ".join(r[0] for r in conn.execute(
            "SELECT legal_finding FROM case_violation WHERE case_id=?", (case["id"],)))
        text = " ".join(str(case[k] or "") for k in ("case_summary", "scheme")) + " " + violations

        natures = []
        if re.search(r"虚增|虚构|伪造|造假|虚假记载", text):
            natures.append("NAT_FRAUD")
        if re.search(r"占用|归集|非经营性", text):
            natures.append("NAT_OCCUPY")
        if re.search(r"未披露|重大遗漏|信息披露|虚假陈述", text):
            natures.append("NAT_DISCLOSE")
        if re.search(r"未勤勉尽责|函证|审计程序|职业怀疑", text):
            natures.append("NAT_AUDIT")
        outputs[(case["id"], "case_nature")] = json.dumps(
            {"value_ids": natures or ["NAT_DISCLOSE"], "basis": "离线启发式：案情关键词"},
            ensure_ascii=False)

        region = next((code for name, code in _REGION_HINT.items()
                       if name in str(case["party"] or "")), "REG_OTHER")
        # 故意注入一个词表外的 ID，验证硬校验确实会拦截自造标签
        ids = ["REG_GD", "REG_SH"] if case["id"] == "RCA01" else [region]
        outputs[(case["id"], "region")] = json.dumps(
            {"value_ids": ids, "basis": "离线启发式：当事人名称推断，需人工复核"},
            ensure_ascii=False)
    return outputs


# --------------------------------------------------------------------------- #
# 报告
# --------------------------------------------------------------------------- #
def render_report(mode: str, model_name: str, case_count: int, stat: dict,
                  report: dict, rejected_samples: list, promoted: dict,
                  promote_requested: bool = False, threshold: float = 0.90) -> str:
    lines = [
        "# 标签打标准确率评测",
        "",
        f"- 运行时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 模式：**{mode}**（模型：`{model_name}`，prompt 版本 `{PROMPT_VERSION}`）",
        f"- 样本：{case_count} 个案例 × {len(MODEL_DIMENSIONS)} 个语义维度 = "
        f"{case_count * len(MODEL_DIMENSIONS)} 次打标",
        f"- gold 集：`entity_tag` 中 source 为 {', '.join(GOLD_SOURCES)} 的 175 条标注，只读",
        "",
        "> 离线模式的分数只用于验证「链路 + 评测器」可跑通，**不是真实模型准确率**；",
        "> 配置 `AUDIT_LLM_API_KEY` 后重跑同一脚本，才是可用于决策的评测结果。",
        "",
        "## 调用统计",
        "",
        f"- 调用次数：{stat['calls']}；通过校验标签：{stat['accepted']}；"
        f"拦截越界/重复：{stat['rejected']}；解析失败：{stat['parse_errors']}",
        "",
        "## 逐维度 P / R / F1",
        "",
        "| 维度 | TP | FP | FN | Precision | Recall | F1 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for dim, m in report["dimensions"].items():
        lines.append(f"| {dim} | {m['tp']} | {m['fp']} | {m['fn']} | "
                     f"{m['precision']:.3f} | {m['recall']:.3f} | {m['f1']:.3f} |")
    o = report["overall"]
    lines += [f"| **总体** | {o['tp']} | {o['fp']} | {o['fn']} | "
              f"{o['precision']:.3f} | {o['recall']:.3f} | {o['f1']:.3f} |", ""]

    lines += ["## 词表硬校验留痕", ""]
    if rejected_samples:
        for case_id, dim, raw, rejected in rejected_samples[:5]:
            lines.append(f"- `{case_id}` / `{dim}`：拦截 `{rejected}`；原始输出 `{raw}`")
    else:
        lines.append("- 本轮没有越界输出。")
    lines += ["", "## 晋升情况", ""]
    if promoted:
        for dim, (f1, n) in promoted.items():
            lines.append(f"- `{dim}`：F1={f1:.3f} 达标，晋升 {n} 条（只增不删，未覆盖 gold）")
    elif promote_requested:
        lines.append(f"- 已执行晋升检查（阈值 {threshold:.2f}），但**没有任何维度达标**，"
                     "因此一条标签都没写入 `entity_tag`——闸门生效。")
    else:
        lines.append("- 未执行晋升（默认 dry-run）。达标后加 `--promote --threshold 0.90`。")

    lines += [
        "",
        "## 结论与下一步",
        "",
        "1. 链路已跑通：prompt 钉死词表 → JSON 解析 → 越界硬校验 → 提案表 → gold 评测。",
        "2. `case_nature` 从库内文本关键词即可较高还原，说明该维度可优先规则化；",
        "   `region` 库内无字段，必须靠模型外部知识，且应保留人工复核标记。",
        "3. 填 `AUDIT_LLM_API_KEY`（及可选 `AUDIT_LLM_BASE_URL` / `AUDIT_LLM_MODEL`）后重跑，",
        "   得到真实准确率；低于阈值就不让模型接管增量打标。",
        "4. gold 175 条全程只读，提案只存内存，不落库，避免自评自。",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("auto", "live", "offline"), default="auto")
    ap.add_argument("--promote", action="store_true", help="达标后晋升到 entity_tag")
    ap.add_argument("--threshold", type=float, default=0.90)
    args = ap.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    case_ids = [r[0] for r in conn.execute("SELECT id FROM case_record ORDER BY id")]

    client = None
    mode = "离线验证"
    if args.mode in ("auto", "live"):
        try:
            client = OpenAICompatibleLLM()
            mode = "真实模型"
        except NoCredentials as exc:
            if args.mode == "live":
                raise SystemExit(str(exc))
    if client is None:
        client = ScriptedLLM(offline_outputs(conn))

    pipeline = TagPipeline(conn, client)
    stat = pipeline.run(case_ids)
    report = evaluate(conn, pipeline.proposals)

    rejected_samples = [
        (p["case_id"], p["dimension"], p["raw_response"],
         json.dumps(p["rejected"], ensure_ascii=False))
        for p in pipeline.proposals if p["rejected"]
    ][:5]

    promoted = {}
    if args.promote:
        for dim, m in report["dimensions"].items():
            if m["f1"] >= args.threshold:
                promoted[dim] = (m["f1"], promote(conn, pipeline.proposals, dim, m["f1"]))

    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(render_report(mode, client.name, len(case_ids), stat, report,
                                    rejected_samples, promoted, args.promote,
                                    args.threshold), encoding="utf-8")
    print(f"模式：{mode}（{client.name}）")
    print(f"统计：{stat}")
    for dim, m in report["dimensions"].items():
        print(f"  {dim:15s} P={m['precision']:.3f} R={m['recall']:.3f} F1={m['f1']:.3f}")
    print(f"  总体            P={report['overall']['precision']:.3f} "
          f"R={report['overall']['recall']:.3f} F1={report['overall']['f1']:.3f}")
    if args.promote:
        print(f"晋升：{promoted or '已检查，无维度达标，0 条写入（闸门生效）'}")
    else:
        print("晋升：未执行（dry-run）")
    print(f"报告：{RESULT}")
    conn.close()


if __name__ == "__main__":
    main()
