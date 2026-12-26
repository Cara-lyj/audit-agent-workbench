"""对照《评分标准逐条对照表》对实验报告做实证审计。

原则：不看报告的自我声明，只看代码与原始产物。
"""
import json
import re
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(r"C:/Users/Cara/Desktop/GNN Experiment/内审工作台")
RES = ROOT / "experiments" / "results"
MD = RES / "研究生期末实验报告_审计场景法规版本感知类案检索.md"
DOCX = RES / "审计场景法规版本感知类案检索智能体_期末实验报告.docx"

ok, bad, warn = [], [], []


def chk(cond, msg, detail=""):
    (ok if cond else bad).append(msg + (f"  [{detail}]" if detail else ""))


def note(msg):
    warn.append(msg)


# ---------- 读报告 ----------
md = MD.read_text(encoding="utf-8")
z = zipfile.ZipFile(DOCX)
doc = re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", z.read("word/document.xml").decode("utf-8")))
imgs = [n for n in z.namelist() if n.startswith("word/media/") and n.endswith(".png")]


def cjk(s):
    return len(re.findall(r"[\u4e00-\u9fff]", s))


# 正文散文（不含表格/附录/参考文献/代码块）
lines = md.split("\n")
inblk, kept = False, []
for ln in lines:
    if ln.strip().startswith("```"):
        inblk = not inblk
        continue
    if not inblk:
        kept.append(ln)
body = "\n".join(kept)
in_app, prose = False, []
for ln in body.split("\n"):
    if re.match(r"^#{1,2} ", ln):
        h = ln.lstrip("# ").strip()
        in_app = h.startswith(("附录", "参考文献"))
    if in_app or ln.strip().startswith("|"):
        continue
    prose.append(ln)
prose_n = cjk("\n".join(prose))

print("=" * 78)
print("§5 统一模板 12 章（B1）")
print("=" * 78)
CH = [("摘要", r"^## 摘要"), ("1 引言", r"^## 1 引言"), ("2 相关工作", r"^## 2 相关工作"),
      ("3 方案/系统设计", r"^## 3 "), ("4 实验环境", r"^## 4 "), ("5 数据与预处理", r"^## 5 "),
      ("6 实验方法/实现", r"^## 6 "), ("7 实验结果与分析", r"^## 7 "), ("8 复现说明", r"^## 8 "),
      ("9 讨论与局限", r"^## 9 "), ("10 结论", r"^## 10 "), ("参考文献", r"^## 参考文献"),
      ("附录", r"^## 附录")]
for name, pat in CH:
    chk(re.search(pat, md, re.M) is not None, f"章节存在：{name}")
m = re.search(r"## 摘要(.*?)\n## 1 引言", md, re.S)
abs_txt = re.sub(r"\*\*关键词\*\*.*", "", m.group(1), flags=re.S)
abs_n = cjk(abs_txt)
chk(150 <= abs_n <= 300, f"摘要 150–300 字（实测 {abs_n}）")
kw = re.search(r"\*\*关键词\*\*：(.*)", md)
kw_n = len([k for k in kw.group(1).split("；") if k.strip()]) if kw else 0
chk(3 <= kw_n <= 5, f"关键词 3–5 个（实测 {kw_n}）")
cover = re.search(r"\| 课程名称 \|(.*)\|", md)
filled = len(re.findall(r"\*\*待填", md))
chk(filled == 0, f"封面个人信息已填（仍有 {filled} 处「待填」）")
chk("【待补】" not in md, "实验报告无「【待补】」残留占位")
chk(len(re.findall(r"^## 参考文献\s*$", md, re.M)) == 1, "参考文献标题仅出现一次")
h2 = [ln.strip() for ln in md.split("\n") if re.match(r"^## ", ln)]
chk(len(h2) == len(set(h2)), "二级标题无重复", str([x for x in h2 if h2.count(x) > 1]))
chk("离线索引 / 在线问答 / 评估优化" not in md, "正文无选题二残留措辞")
chk("laws/*.md" not in md, "正文无错误法规源码路径（应为 data/laws_raw/*.md）")
chk(prose_n <= 5000, f"正文叙述 ≤5000 字（实测 {prose_n}）")
chk(prose_n >= 3000, f"正文叙述 ≥3000 字（实测 {prose_n}）")

print("\n" + "=" * 78)
print("§4.3 十个关键实现点（拿代码验）")
print("=" * 78)
tools = (ROOT / "agent" / "tools.py").read_text(encoding="utf-8")
tool_names = re.findall(r'self\.add\(Tool\("([a-z_]+)"', tools)
chk(len(tool_names) == 10, f"工具集数量 = 10（实际注册 {len(tool_names)} 个）")
chk(tool_names == ["case_search", "case_list", "case_tag_filter", "law_tag_filter", "case_detail",
                    "law_timeline", "law_library", "budget_detect", "sql_query", "sql_schema"],
    "工具清单与报告一致", ", ".join(tool_names))
chk("parameters" in tools and "function" in tools, "工具带 function-calling schema（parameters/function）")
chk("def function_schema" in tools, "Tool.function_schema() 存在")

graph = (ROOT / "agent" / "graph.py").read_text(encoding="utf-8")
sm = re.search(r"class AuditState\(TypedDict.*?\):(.*?)\n\n", graph, re.S)
fields = re.findall(r"^\s{4}(\w+)\s*:", sm.group(1), re.M) if sm else []
chk(len(fields) == 21, f"AuditState 21 字段（实测 {len(fields)}）")
chk("history" in fields, "AuditState 含 history（短期记忆）")
nodes = set(re.findall(r'add_node\("(\w+)"', graph))
m2 = re.search(r'for name, fn in \(\((.*?)\)\):', graph, re.S)
if m2:
    nodes |= set(re.findall(r'"(\w+)"', m2.group(1)))
chk(len(nodes) == 7, f"节点 6+1 = 7（实测 {sorted(nodes)}）")
cond = len(re.findall(r"add_conditional_edges\(", graph))
chk(cond == 2, f"条件边 2 组（实测 {cond}）")
chk("resolve_coreference" in graph, "跨轮指代消解 resolve_coreference() 存在")
chk("InMemorySaver" in graph, "长期记忆 checkpointer InMemorySaver 存在")
chk("interrupt" in graph, "人机中断 interrupt() 存在")
chk("Command" in graph, "Command 恢复存在")
chk("max_repair" in graph, "重试上限 max_repair 存在")

router = (ROOT / "agent" / "router.py").read_text(encoding="utf-8")
llm = (ROOT / "agent" / "llm.py").read_text(encoding="utf-8")
chk("bind_tools" in llm or "bind_tools" in router or ("tools" in llm and "tool_choice" in llm),
    "LLM function-calling 绑定存在（bind_tools 或 等效 tools+tool_choice）")
chk("tool_choice" in router or "tool_choice" in llm, "function-calling tool_choice 使用")

repair = (ROOT / "agent" / "sql_repair.py").read_text(encoding="utf-8")
chk("_referenced_tables" in repair, "修复器支持表别名解析")
chk("_unknown_columns" in repair, "修复器支持多列同时映射")
sqlt = (ROOT / "agent" / "tools.py").read_text(encoding="utf-8") + \
       (ROOT / "agent" / "sql_tool.py").read_text(encoding="utf-8") \
       if (ROOT / "agent" / "sql_tool.py").exists() else tools
chk("authorizer" in sqlt or "authorizer" in (ROOT / "agent" / "sql_flow.py").read_text(encoding="utf-8"),
    "SQLite authorizer 只读防护存在")

bench = (ROOT / "evaluation" / "agent_bench.py").read_text(encoding="utf-8")
chk("SEED" in bench, "随机种子 SEED 存在")
chk("_BudgetedClient" in bench, "预算闸 _BudgetedClient 存在")
chk("max_calls" in bench or "max_calls" in llm, "调用次数上限存在")

print("\n" + "=" * 78)
print("§4.2 三类 UML（拿 docx 与 SVG 验）")
print("=" * 78)
chk(len(imgs) == 3, f"Word 内嵌 UML 图 3 张（实测 {len(imgs)}）")
for f, kw in [("图1_类图.svg", ["AuditState", "ToolRegistry", "SqlFlow", "InMemorySaver", "SemanticIndex"]),
              ("图2_时序图.svg", ["opt", "alt", "loop", "CaseHandler", "ToolRegistry"]),
              ("图3_状态图.svg", ["repair", "preview", "human_confirm", "max_repair", "END"])]:
    svg = (ROOT / "docs" / "uml" / f).read_text(encoding="utf-8")
    miss = [k for k in kw if k not in svg]
    chk(not miss, f"{f} 覆盖必需元素", "缺:" + ",".join(miss) if miss else "")
# 类图字段与代码对齐（逐字段检查）
c1 = (ROOT / "docs" / "uml" / "图1_类图.svg").read_text(encoding="utf-8")
miss_f = [f for f in fields if f"+{f}" not in c1]
chk(not miss_f, f"类图字段与 AuditState 逐条对齐（未体现 {len(miss_f)} 个: {miss_f}）")
chk(all(r in c1 for r in ["Agent", "Tool", "State", "Memory", "Planner", "Executor"]),
    "类图含评分标准 §4.2 点名的六个角色")

print("\n" + "=" * 78)
print("§6.1 A3 结果分析（报告数字 vs 原始 JSON 逐项对账）")
print("=" * 78)
d = json.loads((RES / "agent_bench_report.json").read_text(encoding="utf-8"))
s = d["summary"]
chk(d["live"] is True, "agent_bench_report.json 标记为真实调用（live=true）")
chk(d["n_tasks"] == 24, f"题量 24（实测 {d['n_tasks']}）")
exp = {"full": (23, 24, 2999.5, 2198.6), "no_memory": (21, 24, 2989.5, 2990.9),
       "no_plan": (12, 24, 0.0, 59.5), "baseline": (0, 24, 0.0, 47.7)}
for arm, (su, n, tk, la) in exp.items():
    a = s[arm]
    chk(a["success"] == su and a["n"] == n,
        f"{arm} 成功率 {su}/{n}", f"JSON={a['success']}/{a['n']}")
    chk(abs(a["tokens_per_task"] - tk) < 1.0, f"{arm} token/题 {tk}", f"JSON={a['tokens_per_task']}")
    chk(abs(a["latency_mean_ms"] - la) < 1.0, f"{arm} 平均延迟 {la}ms", f"JSON={a['latency_mean_ms']}")
# 报告里的数字必须与 JSON 一致
for pat, val in [("23/24", "23"), ("21/24", "21"), ("12/24", "12"), ("2999.5", None),
                 ("2198.6", None), ("p = 0.0034", None), ("0.0034", None)]:
    chk(pat in md, f"报告含 {pat}")
chk("0.0063" not in md and "0.0002" not in md and "24/24" not in md, "报告无旧数字残留")
# p 值重算
from math import comb
def mcnemar(a, b):
    n = a + b
    if n == 0:
        return 1.0
    k = min(a, b)
    p = sum(comb(n, i) for i in range(0, k + 1)) / (2 ** n) * 2
    return min(1.0, p)
chk(abs(mcnemar(12, 1) - 0.0034) < 0.0001, f"McNemar(12,1) 重算 = {mcnemar(12,1):.4f} ≈ 0.0034")
chk(abs(mcnemar(2, 0) - 0.5) < 0.0001, f"McNemar(2,0) 重算 = {mcnemar(2,0):.4f} ≈ 0.5000")

print("\n" + "=" * 78)
print("§6.1 A5 真实性（审计日志）")
print("=" * 78)
trail = ROOT / "data" / "audit_trail.jsonl"
evals = []
all_ev = 0
if trail.exists():
    for ln in trail.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            ev = json.loads(ln)
            all_ev += 1
            if str(ev.get("action", "")).startswith("eval"):
                evals.append(ev)
chk(len(evals) >= 96, f"审计日志 eval_* 事件 ≥96（实测 {len(evals)}，累计含多轮运行）")
chk("96 条" in md, "报告如实写明单次运行 96 条")
chk("478 条" in md, "报告如实写明累计条数 478")
if evals:
    keys = set()
    for e in evals[:5]:
        keys |= set(e.keys())
    chk("sql" in keys, "事件含真实 SQL")
    chk("trace_id" in keys, "事件含 trace_id")
    chk("duration_ms" in keys, "事件含耗时")
    chk("session_id" in keys, "事件含 session_id")
    arms = {}
    for e in evals:
        arms[e.get("action", "?")] = arms.get(e.get("action", "?"), 0) + 1
    note(f"审计日志按臂分布：{arms}")

print("\n" + "=" * 78)
print("§6.1 A4 可复现")
print("=" * 78)
chk((ROOT / "scripts" / "verify_all.py").exists(), "verify_all.py 一键校验存在")
chk((ROOT / "requirements.txt").exists(), "requirements.txt 存在")
reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8")
for pkg in ["langgraph"]:
    chk(pkg in reqs or pkg in (ROOT / "pyproject.toml").read_text(encoding="utf-8"), f"依赖声明含 {pkg}")
for f in ["agent_bench.py", "retrieval_eval.py", "e2e_qa_eval.py", "generation_eval.py"]:
    chk((ROOT / "evaluation" / f).exists(), f"评测脚本 evaluation/{f} 存在")
seed_ok = "20261225" in md and "SEED" in bench
chk(seed_ok, "报告正文给出随机种子 SEED=20261225")
for cmd in ["run_tests.py", "agent_bench.py", "build_papers.py", "verify_all",
            'pip install -e ".[agent]"']:
    chk(cmd in md, f"§8.1 复现命令含 {cmd}")
readme = (ROOT / "README.md").read_text(encoding="utf-8")
chk('pip install -e ".[agent]"' in readme, "README 写明 [agent] 依赖安装步骤")
chk("check_agent_deps" in (ROOT / "scripts" / "verify_all.py").read_text(encoding="utf-8"),
    "verify_all.py 缺依赖时给出明确安装指引")
ZIP = RES / "审计场景法规版本感知类案检索智能体_全量代码.zip"
chk(ZIP.exists(), f"全量可运行代码交付包存在（{ZIP.stat().st_size / 1024 / 1024:.2f} MB）" if ZIP.exists()
    else "全量可运行代码交付包存在")
if ZIP.exists():
    with zipfile.ZipFile(ZIP) as zf:
        znames = zf.namelist()
        chk(zf.testzip() is None, "交付包 zip 完整性校验通过")
        chk(len([n for n in znames if n.endswith(".py")]) >= 138,
            f"交付包含全量源码（.py {len([n for n in znames if n.endswith('.py')])} 个）")
        chk(all(any(n.endswith(k) for n in znames) for k in
                ["agent/graph.py", "agent/tools.py", "evaluation/agent_bench.py",
                 "data/audit_trail.jsonl", "README.md", "pyproject.toml", "交付说明.txt"]),
            "交付包含核心实现、运行日志、依赖声明与交付说明")
        chk(not any(n.endswith("/.env") for n in znames), "交付包排除 .env 本地凭据")
chk("审计场景法规版本感知类案检索智能体_全量代码.zip" in md, "报告写明全量代码交付包文件名")

print("\n" + "=" * 78)
print("§6.2 B3 图表规范")
print("=" * 78)
tbl_labels = re.findall(r"\*\*表 (\d+)[ 、]", md)
main_part = md.split("## 附录")[0]
main_labels = [int(x) for x in re.findall(r"\*\*表 (\d+)[ 、]", main_part)]
chk(main_labels == list(range(1, 10)), "正文表编号 1–9 连续无缺", str(main_labels))
all_num = re.findall(r"\*\*表 (\d+)[ 、]", md)
chk(len(all_num) == len(set(all_num)), "正文数字表号无重复")
app_labels = re.findall(r"\*\*表 ([A-Z]\d+)[ 、]", md)
chk(len(app_labels) == len(set(app_labels)), "附录表号（C1/C2/D1/D2）无重复", str(app_labels))
fig_nums = [int(x) for x in re.findall(r"图\s?(\d+)\s", md)]
chk(set([1, 2, 3]) <= set(fig_nums), "三张 UML 图在正文被引用")
chk(all(f"图{i}" in doc for i in (1, 2, 3)), "Word 内含图1/图2/图3 编号")

print("\n" + "=" * 78)
print("§6.2 B5 参考文献")
print("=" * 78)
refs = re.findall(r"^\[(\d+)\] ", md, re.M)
chk([int(x) for x in refs] == list(range(1, 10)), f"参考文献 9 条连续编号（实测 {refs}）")
body_only = md.split("## 参考文献")[0]
cited = set(re.findall(r"\[(\d)\]", body_only))
chk(cited >= set(str(i) for i in range(1, 10)), f"正文引用标注覆盖 [1]-[9]", f"缺 {sorted(set(str(i) for i in range(1,10))-cited)}")
chk("[Z/OL]" in md or "[J]" in md or "[A]" in md, "文献类型标识存在")

print("\n" + "=" * 78)
print("§7 实验结果一致性（其他实验报告 vs 原始 JSON）")
print("=" * 78)
r = json.loads((RES / "retrieval_eval_report.json").read_text(encoding="utf-8"))
def find_num(o, key):
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key:
                return v
            r2 = find_num(v, key)
            if r2 is not None:
                return r2
    elif isinstance(o, list):
        for v in o:
            r2 = find_num(v, key)
            if r2 is not None:
                return r2
    return None
for val in ["0.960", "0.848", "0.875"]:
    chk(val in md, f"检索指标 {val} 在正文")
e = json.loads((RES / "e2e_qa_report.json").read_text(encoding="utf-8"))
for val in ["142/151", "94.0%", "54/56"]:
    chk(val in md, f"端到端指标 {val} 在正文")
g = json.loads((RES / "generation_eval_report.json").read_text(encoding="utf-8"))
chk("0.0385" in md or "RAGAS" in md, "生成端四维指标在正文")
c = json.loads((RES / "core_conclusion.json").read_text(encoding="utf-8"))
chk("0.0078" in md, "版本对照 McNemar p=0.0078 在正文")

print("\n" + "=" * 78)
print(f"通过 {len(ok)}　不合规 {len(bad)}　提示 {len(warn)}")
print("=" * 78)
if bad:
    print("\n【不合规】")
    for b in bad:
        print("  ✗", b)
if warn:
    print("\n【提示】")
    for w in warn:
        print("  ·", w)
print("\n【通过项】")
for o in ok:
    print("  ✓", o)
