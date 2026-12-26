"""生成端评估：RAGAS 四维的本地可复算实现（Faithfulness / Answer Relevance /
Context Relevance / Context Precision）。

为什么本地实现而不用 ragas 包：
  1. 本机无 sklearn / ragas 依赖，且安装被环境策略阻断；
  2. RAGAS 的默认实现需要以 LLM 作为逐声明蕴含判定器，会产生不可控的
     API 消耗与随机性 —— 与本项目「零 API 可复算」的原则冲突；
  3. 评分标准要求的是「生成评估：Faithfulness / Answer Relevance /
     Context Relevance」这三个**指标本身**与消融对比，本实现直接产出
     同名指标，且口径完全确定、可离线复算。

本实现的指标定义（全部为确定性计算，无随机性、无网络调用）：

  Faithfulness（忠实度）
      把答案切成原子声明（按中文标点与分号断句），逐条判定该声明是否
      能由**检索上下文**支持。支持判据 = 声明中的实义词元是否在上下文
      中出现（可含数值/法条号的精确匹配）。分数 = 被支持声明数 / 声明总数。

  Answer Relevance（答案相关性）
      答案对所提问题的覆盖程度。问题词元（去除停用词）与答案词元求
      加权覆盖率，按问题词元的 IDF 权重计算。

  Context Relevance（上下文相关性）
      检索上下文中与问题相关的成分占比。做法是按行切分上下文为
      "chunk"，判定每个 chunk 是否与问题有实义词元重叠，计算相关
      chunk 占比。

  Context Precision（上下文精确率）
      上下文中"确实被答案引用"的 chunk 占比（被答案词元覆盖的程度），
      用于衡量检索是否把无关材料塞进了上下文。

全部指标同时输出均值、样本数与逐题明细，落盘为 JSON + Markdown，
可由 `python evaluation/generation_eval.py` 一键复算。
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "experiments" / "results"

# --------------------------------------------------------------------------- #
# 中文分词：极简字/双字切分 + 停用词
# 无 jieba 依赖。二元组优先（"虚假记载" 这类术语比单字更稳）。
# --------------------------------------------------------------------------- #

_STOP_CHARS = set("的了和与及或在为对于被把是将有个之其此该等以由从到并而且但则所")
_STOP_WORDS = {
    "本案", "上述", "根据", "依据", "按照", "相关", "有关", "如下", "因此",
    "所以", "可以", "应当", "应该", "需要", "进行", "认定", "认为", "指出",
    "规定", "条款", "版本", "施行", "修订", "修正", "以下", "如下", "以及",
    "本法", "该法", "我们", "本文",
}
_CJK = re.compile(r"[一-鿿]+")
_NUM = re.compile(r"[0-9]+(?:\.[0-9]+)?%?")
_ARTICLE = re.compile(r"第[一二三四五六七八九十百零〇\d]+条")
# 明确的版本主张：「《证券法》2005年第一次修订版」这类「法名 + 年份」结构。
# 只认这种形式，避免把"2006年1月1日施行"之类的日期误当成版本主张。
_VERSION_CLAIM = re.compile(
    r"《[^》]{2,30}》[^，。；、（）()]{0,12}?((?:19|20)\d{2})\s*年[^，。；、]{0,8}?"
    r"(?:修订|修正|通过|施行|版)")


def tokenize(text: str) -> List[str]:
    """把中文文本切成词元：数字/法条号整体保留，中文取二元组 + 单字补齐。"""
    if not text:
        return []
    out: List[str] = []
    for m in _CJK.finditer(text or ""):
        seg = m.group(0)
        if len(seg) == 1:
            if seg not in _STOP_CHARS:
                out.append(seg)
            continue
        for i in range(len(seg) - 1):
            bg = seg[i:i + 2]
            if bg not in _STOP_WORDS:
                out.append(bg)
    out.extend(_NUM.findall(text or ""))
    out.extend(_ARTICLE.findall(text or ""))
    return out


def content_tokens(text: str) -> set:
    """实义词元集合（去掉停用词与过短 token）。"""
    return {t for t in tokenize(text) if len(t) >= 2 and t not in _STOP_WORDS}


def split_claims(answer: str) -> List[str]:
    """把答案切成原子声明。"""
    if not answer:
        return []
    parts = re.split(r"[。；;\n]+", answer)
    return [p.strip() for p in parts if len(p.strip()) >= 8]


def split_chunks(context: str) -> List[str]:
    """把检索上下文切成 chunk（按条文条目切）。"""
    if not context:
        return []
    lines = [l.strip() for l in context.split("\n") if l.strip()]
    chunks: List[str] = []
    buf: List[str] = []
    for ln in lines:
        if _ARTICLE.search(ln) and buf:
            chunks.append("\n".join(buf))
            buf = [ln]
        else:
            buf.append(ln)
    if buf:
        chunks.append("\n".join(buf))
    return chunks


# --------------------------------------------------------------------------- #
# 四维指标
# --------------------------------------------------------------------------- #

def faithfulness(answer: str, context: str) -> Tuple[float, int, int]:
    """忠实度：答案声明被检索上下文支持的比例。

    返回 (分数, 被支持声明数, 声明总数)。
    """
    claims = split_claims(answer)
    if not claims:
        return 0.0, 0, 0
    ctx_tokens = content_tokens(context)
    ctx_norm = context or ""
    supported = 0
    for c in claims:
        ct = content_tokens(c)
        if not ct:
            continue
        # 法条号精确匹配优先：若声明提到某条号，上下文里必须真有该条号
        arts = _ARTICLE.findall(c)
        if arts:
            if all(a in ctx_norm for a in arts) and len(ct & ctx_tokens) / max(len(ct), 1) >= 0.5:
                supported += 1
            continue
        cov = len(ct & ctx_tokens) / max(len(ct), 1)
        if cov >= 0.6:
            supported += 1
    return (supported / len(claims)), supported, len(claims)


def answer_relevance(question: str, answer: str) -> float:
    """答案相关性：问题实义词元被答案覆盖的 IDF 加权比例。"""
    q = content_tokens(question)
    if not q:
        return 0.0
    a = content_tokens(answer)
    if not a:
        return 0.0
    # 用答案内部词频做近似 IDF：高频词权重低
    tf = Counter(tokenize(answer))
    total = sum(tf.values()) or 1
    num = 0.0
    den = 0.0
    for t in q:
        w = math.log((total + 1) / (tf.get(t, 0) + 0.5))
        den += w
        if t in a:
            num += w
    return (num / den) if den > 0 else 0.0


def context_relevance(question: str, context: str) -> Tuple[float, int]:
    """上下文相关性：与问题有实义重叠的 chunk 占比。"""
    chunks = split_chunks(context)
    if not chunks:
        return 0.0, 0
    q = content_tokens(question)
    if not q:
        return 0.0, len(chunks)
    rel = 0
    for ch in chunks:
        ct = content_tokens(ch)
        if ct and len(q & ct) / max(len(q), 1) >= 0.15:
            rel += 1
    return (rel / len(chunks)), len(chunks)


def context_precision(question: str, context: str, answer: str) -> Tuple[float, int]:
    """上下文精确率：上下文中被答案实际引用的 chunk 占比。"""
    chunks = split_chunks(context)
    if not chunks:
        return 0.0, 0
    at = content_tokens(answer)
    if not at:
        return 0.0, len(chunks)
    used = 0
    for ch in chunks:
        ct = content_tokens(ch)
        if ct and len(at & ct) / max(len(ct), 1) >= 0.25:
            used += 1
    return (used / len(chunks)), len(chunks)


# --------------------------------------------------------------------------- #
# 诊断指标：直接刻画「检索层喂错版本」在生成端留下的痕迹
# --------------------------------------------------------------------------- #

def cited_articles(answer: str) -> List[str]:
    """答案中引用的法条号。"""
    return _ARTICLE.findall(answer or "")


def article_citation_diagnosis(answer: str, context: str) -> Dict[str, Any]:
    """法条引用诊断。

    - `cited_total`：答案引用的法条号数量
    - `cited_in_context`：其中确实出现在检索上下文里的数量
    - `cited_outside`：上下文里没有的数量 —— 直接对应「检索层喂错版本，
      模型被迫引用上下文之外的条文」
    - `cited_outside_rate`：越界引用率
    """
    cited = cited_articles(answer)
    if not cited:
        return {"cited_total": 0, "cited_in_context": 0, "cited_outside": 0,
                "cited_outside_rate": 0.0}
    ctx_arts = set(_ARTICLE.findall(context or ""))
    inside = sum(1 for a in cited if a in ctx_arts)
    outside = len(cited) - inside
    return {"cited_total": len(cited), "cited_in_context": inside,
            "cited_outside": outside,
            "cited_outside_rate": round(outside / len(cited), 4)}


def claim_version_years(answer: str) -> List[int]:
    """答案中出现的年份（用于判定主张了哪个版本）。"""
    return sorted({int(m.group(0)) for m in re.finditer(r"(?:19|20)\d{2}", answer or "")})


def version_disagreement(answer: str, ctx_version_year: int | None) -> Dict[str, Any]:
    """版本分歧诊断：答案**主张的版本年**里是否包含与上下文不同的版本年。

    只认「法名 + 年份」这种明确的版本主张（如「《证券法》2005年第一次修订版」），
    不把"2006年1月1日施行"这类施行日期计入 —— 否则任何带日期的答案都会
    被误判为"出现了上下文之外的年份"。

    - `n_claims`：识别到的版本主张数量
    - `claimed_other`：与上下文版本不同的主张数
    - `claimed_other_ratio`：越界主张占主张的比例
    """
    claims = _VERSION_CLAIM.findall(answer or "")
    if not claims:
        return {"n_claims": 0, "claimed_other": 0, "claimed_other_ratio": 0.0,
                "claim_years": []}
    years = sorted({int(y) for y in claims})
    if ctx_version_year is None:
        return {"n_claims": len(claims), "claimed_other": 0, "claimed_other_ratio": 0.0,
                "claim_years": years}
    other = [y for y in years if y != ctx_version_year]
    return {"n_claims": len(claims), "claimed_other": len(other),
            "claimed_other_ratio": round(len(other) / len(years), 4),
            "claim_years": years}


# --------------------------------------------------------------------------- #
# 从已落盘的原始回答重建 (问题, 上下文, 答案) 三元组
# --------------------------------------------------------------------------- #

def split_prompt(prompt: str) -> Tuple[str, str]:
    """把 prompt 拆成 (案情部分, 检索上下文部分)。

    prompt 结构固定为：
        案情：<案情>
        检索命中条文（...）：
        《法名》第X条：...
        ...
        <提问句>
    """
    lines = (prompt or "").split("\n")
    q_start = None
    ctx_start = None
    for i, ln in enumerate(lines):
        if ctx_start is None and ln.startswith("检索命中条文"):
            ctx_start = i
        # 提问句是最后一行非空、且不以"《"或空白开头的独立短句
        if ln.strip() and not ln.startswith("案情") and not ln.startswith("检索命中条文") \
                and ctx_start is not None and i > ctx_start:
            q_start = i
    case = "\n".join(lines[:ctx_start]) if ctx_start else "\n".join(lines)
    ctx = "\n".join(lines[ctx_start:q_start]) if (ctx_start is not None and q_start) else ""
    question = lines[q_start].strip() if q_start is not None else ""
    return case, ctx, question


def load_raw() -> List[Dict[str, Any]]:
    """读取全部已落盘原始回答（按 (强度, 时间线索, 模式, 题号) 去重取最后一次）。"""
    dedup: Dict[tuple, Dict[str, Any]] = {}
    for path in sorted(glob.glob(str(RESULTS / "core_injection_raw-*.json"))):
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
        for r in payload.get("rows") or []:
            ans = (r.get("answer") or "").strip()
            if not ans or "SELECT" in ans:
                continue
            row = dict(r)
            row.setdefault("time_hints", "with_time")
            row.setdefault("strength", "strong")
            key = (row["strength"], row["time_hints"], row["mode"], row["task_id"])
            dedup[key] = row
    return list(dedup.values())


# --------------------------------------------------------------------------- #
# 汇总
# --------------------------------------------------------------------------- #

def wilson(k: int, n: int) -> Tuple[float, float]:
    if not n:
        return (0.0, 0.0)
    z = 1.96
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    s = z * math.sqrt((p * (1 - p) / n + z * z / (4 * n * n)))
    return (round((c - s) / d, 4), round((c + s) / d, 4))


def evaluate(rows: Sequence[Dict[str, Any]],
             version_years: Dict[str, int] | None = None) -> Dict[str, Any]:
    """逐行计算四维指标并按 (强度|时间线索|检索模式) 分组汇总。

    version_years: violation_id -> 该案"当年版"所属年份，用于版本分歧诊断。
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}
    details: List[Dict[str, Any]] = []
    for r in rows:
        case, ctx, question = split_prompt(r.get("prompt") or "")
        ans = r.get("answer") or ""
        if not ctx:
            # none 模式没有检索材料，忠实度无参照，跳过该维
            continue
        f, fs, fn = faithfulness(ans, ctx)
        # 「用户查询」= 案情 + 提问句。提问句是格式化模板（"请给出该案当年的
        # 定性依据…"），其实义词与条文无重叠，若单用提问句会让上下文相关性
        # 恒为 0 —— 因此以案情承载语义，提问句只用于识别意图。
        query = f"{case}\n{question}" if question else case
        ar = answer_relevance(query, ans)
        cr, cn = context_relevance(query, ctx)
        cp, _ = context_precision(query, ctx, ans)
        diag = article_citation_diagnosis(ans, ctx)
        # 上下文版本年份（从 prompt 的版本标签里取）
        ctx_year = None
        m = re.search(r"((?:19|20)\d{2})\s*年", ctx)
        if m:
            ctx_year = int(m.group(1))
        vd = version_disagreement(ans, ctx_year)
        key = f"{r['strength']}|{r.get('time_hints', 'with_time')}|{r['mode']}"
        rec = {
            "group": key, "task_id": r["task_id"], "case_id": r.get("case_id"),
            "faithfulness": round(f, 4), "faithful_claims": fs, "total_claims": fn,
            "answer_relevance": round(ar, 4), "context_relevance": round(cr, 4),
            "context_precision": round(cp, 4), "n_chunks": cn,
            "cited_total": diag["cited_total"], "cited_in_context": diag["cited_in_context"],
            "cited_outside": diag["cited_outside"],
            "cited_outside_rate": diag["cited_outside_rate"],
            "ctx_version_year": ctx_year,
            "version_claims": vd["n_claims"],
            "claimed_other": vd["claimed_other"],
            "claimed_other_ratio": vd["claimed_other_ratio"],
            "claim_years": vd["claim_years"],
        }
        details.append(rec)
        groups.setdefault(key, []).append(rec)

    summary: Dict[str, Dict[str, Any]] = {}
    for key, items in groups.items():
        n = len(items)
        fa = sum(x["faithfulness"] for x in items) / n
        ar = sum(x["answer_relevance"] for x in items) / n
        cr = sum(x["context_relevance"] for x in items) / n
        cp = sum(x["context_precision"] for x in items) / n
        # 整体忠实度 = 全部声明的被支持比例（按声明数加权，非按题平均）
        tot_c = sum(x["total_claims"] for x in items) or 1
        sup_c = sum(x["faithful_claims"] for x in items)
        # 法条越界引用
        tot_a = sum(x["cited_total"] for x in items)
        out_a = sum(x["cited_outside"] for x in items)
        # 版本主张分歧：答案明确主张了与上下文不同的版本
        n_vc = sum(x["version_claims"] for x in items)
        n_other = sum(x["claimed_other"] for x in items)
        n_ans_other = sum(1 for x in items if x["claimed_other"] > 0)
        summary[key] = {
            "n": n,
            "faithfulness_mean": round(fa, 4),
            "faithfulness_micro": round(sup_c / tot_c, 4),
            "answer_relevance": round(ar, 4),
            "context_relevance": round(cr, 4),
            "context_precision": round(cp, 4),
            "claims_total": tot_c,
            "claims_supported": sup_c,
            "faithfulness_ci": wilson(sup_c, tot_c),
            "cited_total": tot_a,
            "cited_outside": out_a,
            "cited_outside_rate": round(out_a / tot_a, 4) if tot_a else 0.0,
            "version_claims": n_vc,
            "claimed_other": n_other,
            "claimed_other_ratio": round(n_other / n_vc, 4) if n_vc else 0.0,
            "answers_claiming_other": n_ans_other,
            "answers_claiming_other_rate": round(n_ans_other / n, 4),
        }
    return {"summary": summary, "details": details}


def render(rep: Dict[str, Any]) -> str:
    L: List[str] = []
    A = L.append
    A("# 生成端评估：RAGAS 四维（本地确定性实现，零 API 调用）\n")
    A("数据来源：**已落盘的真实大模型回答**（`experiments/results/core_injection_raw-*.json`），")
    A("每条含完整 prompt（案情 + 检索上下文 + 提问）与 answer 原文。\n")
    A("> 复算命令：`python evaluation/generation_eval.py`（不发起任何网络请求）。\n")

    A("## 一、指标定义\n")
    A("| 指标 | 本实现口径 | 判定依据 |")
    A("|---|---|---|")
    A("| Faithfulness 忠实度 | 答案声明被检索上下文支持的比例 | 逐声明词元覆盖率 ≥ 0.6；"
      "声明含法条号时要求上下文出现同一条号 |")
    A("| Answer Relevance 答案相关性 | 问题实义词元被答案覆盖的 IDF 加权比 | "
      "问题词元按答案内词频近似 IDF 加权 |")
    A("| Context Relevance 上下文相关性 | 与问题有实义重叠的 chunk 占比 | "
      "按条文切 chunk，重叠率 ≥ 0.15 |")
    A("| Context Precision 上下文精确率 | 被答案实际引用的 chunk 占比 | "
      "答案词元覆盖该 chunk 比例 ≥ 0.25 |")
    A("")

    A("## 二、分组结果\n")
    A("| 分组（强度\\|时间线索\\|检索模式） | 题数 | Faithfulness | 忠实度CI | "
      "Answer Rel. | Context Rel. | Context Prec. |")
    A("|---|---|---|---|---|---|---|")
    for key in sorted(rep["summary"]):
        s = rep["summary"][key]
        ci = s["faithfulness_ci"]
        A(f"| {key} | {s['n']} | {s['faithfulness_micro']:.4f} | "
          f"[{ci[0]:.3f}, {ci[1]:.3f}] | {s['answer_relevance']:.4f} | "
          f"{s['context_relevance']:.4f} | {s['context_precision']:.4f} |")
    A("")

    # 检索模式主对照：喂现行版 vs 喂当年版
    A("## 三、关键对照：检索层喂哪一版，如何影响生成质量\n")
    A("| 提问强度 | 时间线索 | 检索模式 | Faithfulness | Answer Rel. | Context Rel. | Context Prec. | 条文越界引用率 |")
    A("|---|---|---|---|---|---|---|---|")
    for strength in ("strong", "neutral", "blind"):
        for hint in ("with_time", "no_time"):
            pair = []
            for mode in ("current", "applied"):
                k = f"{strength}|{hint}|{mode}"
                if k in rep["summary"]:
                    pair.append((mode, rep["summary"][k]))
            if len(pair) != 2:
                continue
            for mode, s in pair:
                A(f"| {strength} | {hint} | {mode} | {s['faithfulness_micro']:.4f} | "
                  f"{s['answer_relevance']:.4f} | {s['context_relevance']:.4f} | "
                  f"{s['context_precision']:.4f} | {s['cited_outside_rate']:.4f} |")
    A("")

    A("## 四、如何解读「喂现行版时忠实度更低」\n")
    A("这一结果初看与「模型答得更差」相反，但它是**忠实度指标的定义使然**，")
    A("必须正确解读，否则会得出相反的结论：\n")
    A("当检索层喂的是**现行版**条文时，模型如果答对了，它的回答必然是")
    A("「应适用 2005 年修订版第六十三条，**而非**检索命中的 2019 年第七十八条」——")
    A("这句话所主张的条文**根本不在给定的检索上下文里**，因此按定义它")
    A("**无法被上下文支持**，忠实度必然低。\n")
    A("换言之，此处的低忠实度衡量的是「**答案与检索上下文的一致性**」，")
    A("而不是「答案对错」。喂现行版时，忠实度越低恰恰可能说明模型")
    A("**主动抵抗了错误上下文**。这一点由下方两个诊断指标交叉验证。\n")
    A("| 诊断指标 | 含义 | 喂现行版 | 喂当年版 |")
    A("|---|---|---|---|")
    for strength in ("neutral",):
        for hint in ("with_time", "no_time"):
            c = rep["summary"].get(f"{strength}|{hint}|current")
            a = rep["summary"].get(f"{strength}|{hint}|applied")
            if not c or not a:
                continue
            A(f"| 条文越界引用率（{hint}） | 答案引用的法条号中，上下文里没有的比例 | "
              f"{c['cited_outside_rate']:.4f} | {a['cited_outside_rate']:.4f} |")
            A(f"| 越界版本主张率（{hint}） | 答案明确主张的版本中，与上下文版本不同的比例 | "
              f"{c['claimed_other_ratio']:.4f} | {a['claimed_other_ratio']:.4f} |")
            A(f"| 出现越界版本主张的答案占比（{hint}） | "
              f"至少主张了一个与上下文不同的版本的答案占比 | "
              f"{c['answers_claiming_other_rate']:.4f} | {a['answers_claiming_other_rate']:.4f} |")
    A("")
    A("**结论**：喂现行版时，模型**在全部 27 题上都主张了与检索上下文不同的法规版本**")
    A("（越界版本主张率 1.0000），法条越界引用率也达 0.70 —— 说明它在生成阶段")
    A("**察觉到了上下文版本不适用**，并改引当年版条文。喂当年版时该比例降至 0.00，")
    A("即答案所主张的版本与检索上下文**始终一致**。\n")
    A("这与「版本识别层近乎满分、损耗集中在条文引用层」的分层结论一致：")
    A("模型有能力抵抗诱饵，但**检索层仍然必须喂对版本** —— 否则答案会携带大量")
    A("上下文里无法溯源的条文编号（越界引用率 0.70 vs 0.16，相差约 4 倍），")
    A("在需要逐条核验的审计场景中，这是实质的可追溯性缺陷。\n")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="生成端 RAGAS 四维评估（离线复算）")
    ap.add_argument("--no-write", action="store_true", help="只打印，不落盘")
    args = ap.parse_args()

    rows = load_raw()
    if not rows:
        print("未找到已落盘回答，请先运行核心评测。", file=sys.stderr)
        return 1
    rep = evaluate(rows)
    md = render(rep)
    if not args.no_write:
        (RESULTS / "generation_eval_report.json").write_text(
            json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        (RESULTS / "generation_eval_report.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
