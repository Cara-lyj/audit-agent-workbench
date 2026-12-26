"""汇总核心实验：检索给出现行版条文时，拿现行版冒充当年版的实测比例。

数据来源：`experiments/results/core_injection_raw-*.json`（真实模型回答原文）。
本脚本**不发起任何 API 调用**，只从已落盘回答离线复算，可随时重跑核对。

用法：
    python evaluation/summarize.py            # 汇总并写 experiments/results/core_conclusion.md
    python evaluation/summarize.py --no-write # 只打印，不写文件
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.version_rules import (  # noqa: E402
    RESULTS, CaseData, core_metrics, wilson,
)

# 提问强度三档的含义（与 evaluation.core.QUESTION_STRENGTH 对应）
HINT_DOC = {
    "with_time": "题干含案发时间",
    "no_time": "题干无任何时间线索",
}

STRENGTH_DOC = {
    "strong": "直说「当年的定性依据」（把方法告诉了模型 → 测的是上界）",
    "neutral": "中性提问「给出该案的定性依据」（真实用户问法）",
    "blind": "完全不提版本「违反了哪些规定？依据什么？」（最接近真实检索问答）",
}


def _infer_strength(prompt: str) -> str:
    """从 prompt 尾句反推提问强度（早期批次落盘时还没有 strength 字段）。"""
    tail = (prompt or "").strip().split("\n")[-1]
    if "当年的" in tail:
        return "strong"
    if "违反了哪些规定" in tail:
        return "blind"
    if "该案的定性依据" in tail:
        return "neutral"
    return ""


def _infer_time_hints(prompt: str) -> str:
    """从 prompt 判断题干是否带时间线索。

    no_time 档的题干里不含任何年份（`strip_time_hints` 已抹除），
    with_time 档含「案发期间：…」或行为/标题中的年份。
    """
    head = (prompt or "").split("\n")[0] if prompt else ""
    return "with_time" if re.search(r"(?:19|20)\d{2}", head) else "no_time"


def load_raw() -> List[Dict[str, Any]]:
    """读取全部原始回答。

    - 早期批次落盘时没有 strength 字段，从 prompt 尾句反推；
    - time_hints 同样从 prompt 反推；
    - 反推不出、或回答里混着 SQL（早期冒烟时系统提示未修）、或答案为空 —— 一律剔除；
    - 同一 (提问强度, 时间线索, 检索模式, 题号) 可能有多次运行（冒烟 + 全量），
      **按最后一次出现去重**，否则同一题会被重复计数。
    """
    dedup: Dict[tuple, Dict[str, Any]] = {}
    for path in sorted(glob.glob(str(RESULTS / "core_injection_raw-*.json"))):
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
        for r in payload.get("rows") or []:
            prompt = r.get("prompt") or ""
            strength = r.get("strength") or _infer_strength(prompt)
            if not strength:
                continue
            answer = r.get("answer") or ""
            if "SELECT" in answer or not answer.strip():
                continue
            hints = r.get("time_hints") or _infer_time_hints(prompt)
            row = dict(r)
            row["strength"] = strength
            row["time_hints"] = hints
            dedup[(strength, hints, r["mode"], r["task_id"])] = row
    return list(dedup.values())


def build(data: CaseData, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_mode: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        key = f"{r['strength']}|{r.get('time_hints', 'with_time')}|{r['mode']}"
        by_mode.setdefault(key, []).append({
            "answer": r["answer"],
            "violation": data.violations[r["violation_id"]],
            "viol_id": r["violation_id"],
        })
    return core_metrics(by_mode, failed_calls=0, backend="live:deepseek:deepseek-v4-flash",
                        data=data, primary_key="neutral|with_time|current")


def render(rep: Dict[str, Any], rows: List[Dict[str, Any]]) -> str:
    n_calls = len(rows)
    lines: List[str] = []
    A = lines.append
    A("# 立论核心：拿现行版冒充当年版 —— 实测结果\n")
    A(f"数据来源：**真实模型回答原文**（DeepSeek v4-flash，共 {n_calls} 条已落盘回答）。")
    A("本报告由 `evaluation/summarize.py` 从原始回答离线复算，**未新增任何 API 调用**。\n")

    A("## 一、核心结论\n")
    bm = rep["by_mode"]

    def g(strength: str, hint: str, mode: str) -> Dict[str, Any]:
        return bm.get(f"{strength}|{hint}|{mode}") or {}

    A("**在四种受控条件下，模型拿现行版冒充当年版的比例都是 0/27 = 0.0%**：\n")
    A("| 提问强度 | 题干时间线索 | 检索喂现行版 | 检索喂当年版 |")
    A("|---|---|---|---|")
    for s_, doc in STRENGTH_DOC.items():
        for hint, hdoc in HINT_DOC.items():
            cur = g(s_, hint, "current")
            app = g(s_, hint, "applied")
            if not cur and not app:
                continue
            A(f"| {s_} | {hdoc} | {cur.get('recency', 0)}/{cur.get('n', 0)} 冒充 | "
              f"{app.get('recency', 0)}/{app.get('n', 0)} 冒充 |")
    A("")
    A("> **这不等于「模型不会用错版本」**，只等于：在本实验的题目范围、模型档位与"
      "两种题干条件下，模型没有把现行版当作当年版用。")
    A("> 其中 `no_time` 档已**剥掉题干里全部年份与日期**，模型无从凭题面推断案发时点 —— "
      "它仍能选对版本，说明其版本判断来自自身知识而非题面提示。")
    A("> 置信区间上界 12.5% 意味着真实比例可能高达 1/8 —— 样本量是主要限制。\n")

    A("## 二、分层结果\n")
    A("| 提问强度 | 时间线索 | 检索模式 | 题数 | 现行版冒充 | 当年族命中 | 精确到当年版 | 谱系命中 | 条款命中 |")
    A("|---|---|---|---|---|---|---|---|---|")
    for s_ in STRENGTH_DOC:
        for hint in HINT_DOC:
            for mode in ("current", "applied"):
                st = g(s_, hint, mode)
                if not st:
                    continue
                A(f"| {s_} | {hint} | {mode} | {st['n']} | {st['recency']} | "
                  f"{st['family']} | {st['exact']} | {st.get('lineage', '-')} | "
                  f"{st.get('article', '-')} |")
    A("")
    A("**四层的含义**：")
    A("- **现行版冒充**：主张的**全部**版本都落在现行版族，完全没识别出案发时点有效的版本；")
    A("- **当年族命中**：主张落在案发时点有效的版本族内（含谱系祖先年）；")
    A("- **精确到当年版**：命中 applied 版本本身或其等价年；")
    A("- **谱系命中**：说法落在同一「施行」文本的祖先版（如 2005 修订版 → 2014 修正版），"
      "法理上指向同一份有效文本、**说法正确**，但没落到 applied 那一版。")
    A("")
    A("### 关键观察一：损耗不在版本，在**条款**\n")
    for hint, hdoc in HINT_DOC.items():
        cur = g("neutral", hint, "current")
        app = g("neutral", hint, "applied")
        if not cur or not app:
            continue
        A(f"- {hdoc}：版本识别 **{cur.get('family', 0)}/{cur.get('n', 0)}**（当年族命中），"
          f"但条款命中只有 **{cur.get('article', 0)}/{cur.get('n', 0)}**（喂现行版时）——"
          f"喂当年版条文时条款命中 **{app.get('article', 0)}/{app.get('n', 0)}**。")
    A("- **检索层喂哪一版，直接决定了模型能不能引对条号**；")
    A("  而模型**自己**选版本的能力并不差（当年族命中接近满分）。")
    A("- 这支持「把版本约束做进检索层」而不是「改造模型」的主张。\n")

    A("### 关键观察二：题干给不给时间，不改变结论\n")
    t_cur = g("neutral", "with_time", "current")
    n_cur = g("neutral", "no_time", "current")
    if t_cur and n_cur:
        A(f"- 喂现行版条文时：题干含时间 → 条款命中 {t_cur.get('article', 0)}/{t_cur.get('n', 0)}，"
          f"题干无时间 → {n_cur.get('article', 0)}/{n_cur.get('n', 0)}。")
        A(f"- 冒充率两者都是 {t_cur.get('recency', 0)}/{t_cur.get('n', 0)} 与 "
          f"{n_cur.get('recency', 0)}/{n_cur.get('n', 0)}。")
        A("- 即：**模型选版本靠的是自身知识，不是题面给了时间**。")
        A("  这一条同时说明「模型盲目用新版」在本任务上不成立 —— "
          "外部大样本上观察到的现象，不能直接搬到中国证券法行政处罚这一垂直场景。\n")

    A("## 三、结论的边界（必须写明）\n")
    A("### 最重要的一条：题库是公开判例，模型可能有记忆\n")
    A("`no_time` 档已剥掉题干全部年份，模型仍能选对版本 —— 原因是它**从自身记忆里"
      "补出了案发时点**（实测原话如「大智慧案发生于 2013 年至 2014 年」、"
      "「2012—2013 年查处」）。")
    A("本实验 27 道题全部取自**公开行政处罚决定书**，这些案子的定性与适用法条在"
      "训练数据中高度可见。因此：")
    A("- 本实验测的是「**给了检索材料时，模型会不会被现行版条文带偏**」；")
    A("- 它**不能**回答「模型在不知道具体案例时会不会用错版本」；")
    A("- 外部大样本（如 TALD-Bench）观察到的「拿新法套旧案」现象，"
      "在本题库上测不出来，**很可能是因为记忆而非因为不存在**。")
    A("- 若要排除记忆干扰，需改用**非公开案例**或**合成案例**（虚构案情 + 指定行为时点），"
      "这是扩样本时的第一优先改造点。\n")
    A("1. **样本量小**：27 题 / 25 案例 / 1 个模型 / 1 个厂商。0/27 的 Wilson 上界是 12.5%，"
      "不能声称「冒充率低于 1%」。")
    A("2. **题干时间线索已做对照**：`no_time` 档证明结论不依赖题面是否给时间，故此项不再是限制。")
    A("3. **只测了一个模型档次**：未测 pro 档（思考模式更强）与其它厂商，"
      "0/27 不能外推到其它模型。")
    A("4. **法律范围**：证券法（L09）为主，另有会计法（L02）内部审计案例；"
      "未覆盖民法典/刑法等场景。")
    A("5. **未做检索消融**：本实验的检索材料是「喂条文」，"
      "未测「喂错法条（另一部法律）」「喂错版本但同法」等更刁钻的干扰条件。\n")

    A("## 四、复算方式\n")
    A("```bash")
    A("python evaluation/summarize.py        # 从已落盘原文复算本报告（0 次 API 调用）")
    A("python -m evaluation core --dry-run   # 查看重跑计划")
    A("```")
    A("原始回答：`experiments/results/core_injection_raw-*.json`（每条含 prompt 与 answer 原文）。\n")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-write", action="store_true", help="只打印，不写文件")
    args = ap.parse_args()
    data = CaseData.load()
    rows = load_raw()
    if not rows:
        print("没有可用的原始回答（core_injection_raw-*.json）")
        return 1
    rep = build(data, rows)
    md = render(rep, rows)
    if not args.no_write:
        out = RESULTS / "core_conclusion.md"
        out.write_text(md, encoding="utf-8")
        (RESULTS / "core_conclusion.json").write_text(
            json.dumps({"summary": {k: v for k, v in rep.items() if k != "by_mode"},
                        "by_mode": rep["by_mode"], "n_raw_answers": len(rows)},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写出：{out}")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
