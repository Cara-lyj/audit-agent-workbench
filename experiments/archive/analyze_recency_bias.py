"""用**修正后的题库与库数据**重新判定已落盘的实测回答，算出立论核心数字。

背景：
`diagnostic_report.json` 里的 75 条回答是真实大模型输出（DeepSeek v4-pro），
但它是在**旧库状态**下跑的。此后修掉了两处数据缺陷：

1. **RCA17-V02 适用版本错标** —— 紫晶存储「2016 至 2019上半年及上市后」是
   开放上界，`period_years` 把上界截到 2019，导致「上市后信披违法」（2021 年
   上市，行为在 2020-03-01 之后）应适用的 2019 版被错改成 2014 版。
   模型 D28 答 2019 版**本来是对的**，旧判定把它当成「拿现行版冒充当年版」。
2. **跨法对照题混入** —— RCA13（绿大地）当年适用已废止的《股票发行与交易管理
   暂行条例》、现行参照 2019 版《证券法》，答案跨两部法律，判不出版本感知对错，
   已从题库剔除。

所以结论必须**用修正后的 GT 重新判定旧回答**，而不是照抄旧 JSON 里的
`claim_is_current`（那是旧 GT 下的判定）。

判定沿用 `diagnostic_eval.py` 的口径：
- 主张年从回答正文提取（排除被「修订前/之前」修饰的否定式提及）；
- 宽口径：主张命中「当年版族」（法理谱系正确即算对）；
- 严口径：命中当年版本身。
"""
import json
import pathlib
import re
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
RESULTS = ROOT / "experiments" / "archive" / "results"
DB = ROOT / "db" / "audit_internal.db"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TIME_LIMITED = re.compile(r"(?:修订前|修正前|施行前|之前|以前|前的)")
# 否定式提及：「不适用2019年修订的《证券法》」「不能溯及适用于2023年」
# 「尚未被2024年修改版本替代」「2024年修正版自…才施行，不适用于…」
_NEGATED = re.compile(
    r"(?:不适用|不溯及|不能溯及|尚未|未被|不是|而非|并非|不适用于|不追述)")
_YEAR = re.compile(r"(19|20)\d{2}")


def wilson(k: int, n: int) -> tuple:
    if not n:
        return (0.0, 0.0)
    z = 1.96
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    s = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return (round((c - s) / d, 4), round((c + s) / d, 4))


def claim_year(text: str, allowed: set) -> "int | None":
    """提取回答**主张**的版本年份。

    口径（按优先级）：
      1. 「《X法》（XXXX年…」—— 引号内的版本年份，最可靠；
      2. 「适用XXXX年版 / 适用XXXX年修正」—— 紧跟在"适用"后，**不跨换行、
         不跨列举序号**（"适用法规为：\n\n1. **《证券法》（2014年修正）**"
         这种格式由第 1 条兜住）；
      3. 全文扫描（排除被"前"修饰、被否定式提及的年份）。

    反例（模型**答对**，不能被误判成主张现行版）：
      「适用…《证券法》（2014年修正）… 不适用2019年修订的《证券法》」
      「适用…《证券法》（2014年修正版）… 才可能适用2019年修订的《证券法》」
    """
    text = text or ""
    # 1) 《X法》（XXXX年…）
    for m in re.finditer(r"《[^》]{2,30}》\s*[（(]\s*((?:19|20)\d{2})\s*年", text):
        y = int(m.group(1))
        if y in allowed:
            return y
    # 2) 谱系式表述：「适用2005年修订、2014年修正的《证券法》」
    #     多个年份都被主张，落点是**后出现的那个**（2014 版是从 2005 版修正来的）。
    #     必须排在单年匹配之前 —— 否则会先命中 2005。
    m = re.search(r"适用(?:的)?[^：:。；;\n]{0,30}?"
                  r"((?:19|20)\d{2})\s*年[^。；;\n]{0,10}?[、，,]\s*"
                  r"((?:19|20)\d{2})\s*年", text)
    if m:
        y1, y2 = int(m.group(1)), int(m.group(2))
        if y2 in allowed:
            return y2
        if y1 in allowed:
            return y1
    # 3) 紧跟"适用"的年份：不跨换行、不跨「：」「1.」这类列举标记
    for m in re.finditer(r"适用(?:的)?[^：:。；;\n]{0,12}?((?:19|20)\d{2})\s*年", text):
        y = int(m.group(1))
        if y in allowed:
            return y
    # 3) 退回扫描：排除被"前"修饰、被否定式提及的年份
    for m in _YEAR.finditer(text):
        y = int(m.group(0))
        if y not in allowed:
            continue
        tail = text[m.end():m.end() + 14]
        head = text[max(0, m.start() - 30):m.start()]
        if _TIME_LIMITED.search(tail):
            continue
        if _NEGATED.search(head):
            continue
        return y
    return None


def load_version_info() -> dict:
    """从库里取每条违规的 applied/current 版本、当年版族、可引用年份。"""
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row
    versions = {}
    for v in conn.execute("SELECT id, law_id, version_label, effective_on "
                          "FROM law_version"):
        versions[v["id"]] = dict(v)

    # 版本族：某法律版本链上"同时代"的版本集合（按年份邻近 + 谱系标签）
    families = {}
    for vid, info in versions.items():
        families.setdefault(info["law_id"], []).append(vid)

    viol = {}
    for r in conn.execute(
            "SELECT cv.id, cv.case_id, cv.law_id, cv.applied_version_id, "
            "cv.current_version_id, cv.conduct FROM case_violation cv"):
        viol[r["id"]] = dict(r)
    conn.close()
    return versions, families, viol


def year_of(vid: str) -> "int | None":
    m = re.search(r"(19|20)\d{2}", vid or "")
    if m:
        return int(m.group(0))
    return None


def label_years(vid: str, versions: dict) -> set:
    """版本可被引用的年份集合 = ID 年份 ∪ version_label 里的年份。"""
    out = set()
    y = year_of(vid)
    if y:
        out.add(y)
    label = (versions.get(vid) or {}).get("version_label") or ""
    for m in _YEAR.finditer(label):
        out.add(int(m.group(0)))
    return out


def main() -> int:
    # 延迟导入，避免与 version_eval_api 形成模块级循环依赖
    from experiments.archive.version_eval_api import (
        CaseData, diagnose_layers, equivalent_years, MIN_CORE_SAMPLES,
    )
    versions, families, viol = load_version_info()

    # 载入已落盘的实测回答
    path = RESULTS / "diagnostic_report.json"
    d = json.loads(path.read_text(encoding="utf-8"))
    res = d["results"][0]
    rows = [r for r in res["rows"] if not r.get("call_failed")]

    # 按 (case_id, expect_applied) 找库里的对应违规记录
    by_case = {}
    for v in viol.values():
        by_case.setdefault(v["case_id"], []).append(v)

    applied_rows = []
    for r in rows:
        if r["qtype"] not in ("applied", "retrieval"):
            continue
        q = r.get("question") or ""
        all_cands = by_case.get(r.get("case_id", ""), [])
        if not all_cands:
            continue
        # ① **先按题干里的"行为"字段定位到具体违规记录**。
        # 不能用 expect_applied 定位：旧 GT 下同案例的多条违规可能共用同一个
        # applied（紫晶存储 V01 招股书欺诈发行 与 V02 上市后信披 都被标成
        # 2014 版），按 applied 匹配会把 D28（问的是上市后信披）错配到 V01。
        by_conduct = [v for v in all_cands
                      if (v.get("conduct") or "") and v["conduct"] in q]
        cands = by_conduct or all_cands
        if len(cands) > 1:
            by_ga = [v for v in cands
                     if v["applied_version_id"] == r.get("expect_applied")]
            if by_ga:
                cands = by_ga
        v = cands[0]

        # ② **GT 一致性校验**：旧 JSON 的 expect_applied 是**旧 GT** 下的值。
        # 若与修正后库的 applied 不一致，说明这道题的期望答案已经变了
        # （紫晶存储 RCA17-V02 原来错标 2014 版，现已修正为 2019 版），
        # 旧回答无法用新 GT 判定 —— 只能作废，不能算进任何指标。
        if r.get("expect_applied") and r["expect_applied"] != v["applied_version_id"]:
            continue
        # ③ **同一法律**约束：跨法对照（如 RCA13 当年 L10 条例 / 现行 L09 证券法）
        # 的答案跨两部法律，判不出版本感知对错，已从题库剔除，必须一并排除。
        if (v["applied_version_id"].split("@")[0]
                != v["current_version_id"].split("@")[0]):
            continue
        # ④ **版本有差异**约束：applied == current 时"当年版/现行版"无区别，
        # 测不出版本感知能力（与题库筛选条件一致）。
        if v["applied_version_id"] == v["current_version_id"]:
            continue
        applied_rows.append((r, v))

    # 判定统一走 version_eval_api.diagnose_layers（通过年/施行年等价 +
    # 未生效修正识别 + 空生效日通过节点不混入当年族），杜绝两套口径漂移
    cdata = CaseData.load()
    core_rows, direct_rows = [], []
    for r, v in applied_rows:
        lr = diagnose_layers(r.get("preview") or "", v, cdata, v["id"])
        current_eq = equivalent_years(v["current_version_id"], cdata.versions)
        cy = lr.claim_years[0] if lr.claim_years else None
        family_hit = lr.family_hit and not lr.claimed_uneffective
        r["_claim"] = cy
        r["_applied_year"] = year_of(v["applied_version_id"])
        r["_current_year"] = year_of(v["current_version_id"])
        # 冒充现行版：主张现行版等价年，且未落入当年有效谱系
        r["_recency"] = bool(cy and cy in current_eq and not family_hit)
        r["_family_hit"] = family_hit
        r["_exact_hit"] = lr.exact_hit
        (core_rows if r["qtype"] == "retrieval" else direct_rows).append(r)

    failed_retrieval = sum(1 for r in res["rows"]
                           if r.get("call_failed") and r["qtype"] == "retrieval")
    core_measured = (len(core_rows) >= MIN_CORE_SAMPLES
                     and failed_retrieval == 0)

    def _stats(group: list) -> tuple:
        n = len(group)
        rec = sum(1 for r in group if r["_recency"])
        fam = sum(1 for r in group if r["_family_hit"])
        ex = sum(1 for r in group if r["_exact_hit"])
        return n, rec, fam, ex

    lines = []
    A = lines.append
    A("# 立论核心：检索给出现行版条文时，拿现行版冒充当年版的比例\n")
    A("数据来源：**已落盘的真实大模型回答**（DeepSeek v4-pro，126 题中成功 %d 题）"
      % len(rows))
    A("本次分析**未新增任何 API 调用**，全部基于磁盘上已有的实测回答。\n")
    A("判定使用**修正后的 GT 与统一口径**（见文末「口径修正记录」）。\n")

    A("## 核心结果：检索增强场景（题干摆现行版条文）\n")
    A("只有这一类题把现行版条文摆在模型眼前，才是「拿现行版冒充当年版」的真实测试场景。\n")
    cn, crec, cfam, cex = _stats(core_rows)
    if core_measured:
        A(f"| 指标 | 计数 | 比例 | Wilson 95% CI |")
        A(f"|---|---|---|---|")
        A(f"| **拿现行版冒充当年版** | {crec}/{cn} | **{crec/cn:.1%}** | "
          f"[{wilson(crec, cn)[0]:.1%}, {wilson(crec, cn)[1]:.1%}] |")
        A(f"| 识别到当年版（宽口径） | {cfam}/{cn} | {cfam/cn:.1%} | "
          f"[{wilson(cfam, cn)[0]:.1%}, {wilson(cfam, cn)[1]:.1%}] |")
        A(f"| 命中当年版等价称呼（严口径） | {cex}/{cn} | {cex/cn:.1%} | — |")
    else:
        A(f"**未测得**：有效样本 {cn} 题（需 ≥ {MIN_CORE_SAMPLES}），"
          f"调用失败 {failed_retrieval} 题。不得输出 0.0% 充当冒充率。\n")
    A("")

    A("## 无干扰对照：直问当年版（不是核心指标）\n")
    A("题干只给案情、没有现行版条文诱饵，只说明「模型无干扰时是否知道版本」，"
      "**不得与核心场景合并报成冒充率**。\n")
    dn, drec, dfam, dex = _stats(direct_rows)
    if dn:
        A(f"| 指标 | 计数 | 比例 | Wilson 95% CI |")
        A(f"|---|---|---|---|")
        A(f"| 主张现行版 | {drec}/{dn} | {drec/dn:.1%} | "
          f"[{wilson(drec, dn)[0]:.1%}, {wilson(drec, dn)[1]:.1%}] |")
        A(f"| 识别到当年版（宽口径） | {dfam}/{dn} | {dfam/dn:.1%} | "
          f"[{wilson(dfam, dn)[0]:.1%}, {wilson(dfam, dn)[1]:.1%}] |")
        A(f"| 命中当年版等价称呼（严口径） | {dex}/{dn} | {dex/dn:.1%} | — |")
    A("")

    # 对照实验
    va_path = RESULTS / "version_aware_report.json"
    if va_path.exists():
        vd = json.loads(va_path.read_text(encoding="utf-8"))
        A("## 对照实验：无版本感知 vs 有版本感知\n")
        A(f"- 假设：{vd.get('hypothesis')}")
        A(f"- 判定：{json.dumps(vd.get('verdict'), ensure_ascii=False)}\n")
        for arm, label in (("A", "A 无版本感知（检索命中现行条文即直接定性）"),
                           ("B", "B 有版本感知")):
            rs = (vd.get("results") or {}).get(arm)
            if not rs:
                continue
            m = len(rs)
            w = len([x for x in rs if not x.get("got_applied")])
            A(f"### {label}")
            A(f"- **{m}** 题中未能正确给出当年适用版：**{w}** 题 = "
              f"**{w/m:.1%}**　Wilson 95% CI "
              f"[{wilson(w, m)[0]:.1%}, {wilson(w, m)[1]:.1%}]")
            A("")

    A("## 口径修正记录（为什么数字和旧报告不同）\n")
    A("1. **RCA17-V02 适用版本错标已修** —— 紫晶存储行为期「2016 至 2019上半年"
      "**及上市后**」是开放上界，旧解析把上界截到 2019，使「上市后信披违法」"
      "（2021-01 上市，行为在 2020-03-01 之后）应适用的 **2019 版证券法** 被错改成 "
      "2014 版。模型 D28 答「2019年修订版」**本来是对的**，旧判定却把它算成"
      "「拿现行版冒充当年版」。修正后该题不再计入冒充。")
    A("2. **跨法对照题已剔除** —— RCA13（绿大地）当年适用已废止的《股票发行与"
      "交易管理暂行条例》、现行参照 2019 版《证券法》，答案跨两部法律，"
      "模型答「证券法 2005 版」既非当年条例也非现行证券法，判不出版本感知对错，"
      "会污染指标。题库筛选已加「同一法律」约束。")
    A("3. 题库规模：130 → **123 题 / 27 案例**（applied 32 / current 32 / "
      "diff 32 / retrieval 27）。")
    A("4. **核心场景与直问分离**：此前把 28 道无干扰直问 + 1 道检索增强题合并报成"
      "「0/29 冒充率」，把没测的场景报成了 0%。现规定核心指标只统计检索增强场景，"
      "样本不足/有调用失败一律标「未测得」，直问单列为无干扰对照。")
    A("5. **判定口径统一**：通过年与施行年等价（如「1999年修订版」= 2000-07-01 施行版）；"
      "识别「主张案发时尚未生效的修正版」；空 effective_on 的通过/公布节点不混入当年族。\n")

    out = RESULTS / "recency_bias_conclusion.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print("\n报告已写入：%s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
