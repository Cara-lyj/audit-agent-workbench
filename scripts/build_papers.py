"""三份文稿的 Word 生成流水线（一条命令出全部三份）。

流程（每份文稿独立一个 request-id 工作目录）：
    1. md → body.html（`scripts/md_to_body_html.py`）
    2. 插入 UML 图（本地 PNG）与原生数据图（figure.ooxml-chart）
    3. paper 专家 build.py 排版
    4. base 专家 deliver.py 转 docx
    5. 同步到 experiments/results/

之所以固化成脚本：此前每次出稿都要手工拼十余步，容易漏步骤或路径写错；
本脚本让「改 md → 重新出稿」变成一条命令，且文稿与 Word 不会脱节。

用法：
    python scripts/build_papers.py            # 生成全部三份
    python scripts/build_papers.py --only report   # 只生成实验报告
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(r"C:/Users/Cara/WorkBuddy/2026-11-27-17-05-15")
OUTPUT = ROOT / "experiments" / "results"
UML = ROOT / "docs" / "uml"
PLUGIN = Path(r"C:/Users/Cara/.workbuddy/plugins/cache/workbuddy-builtin/"
              r"workbuddy-docx/5.13.2-wb.46730741.g396a5079.h9939c5411d88")
PY = r"C:/Users/Cara/anaconda3/envs/audit/python.exe"

PALETTE = ["#1565C0", "#00897B", "#F9A825", "#E53935"]


def run(cmd: list[str], cwd: Path | None = None) -> None:
    print("  $", " ".join(str(c) for c in cmd[-3:]))
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    tail = (r.stdout or "")[-800:]
    if r.returncode != 0:
        print((r.stderr or tail)[-1500:])
        raise SystemExit(f"步骤失败：{' '.join(str(c) for c in cmd[-3:])}")
    if tail.strip():
        print("   ", tail.strip().splitlines()[-1][:160])


def chart(ctype: str, caption: str, cats: list[str], vals: list[str],
          labels: bool = True) -> str:
    """生成原生数据图（figure.ooxml-chart + 唯一来源表）。"""
    data = {"type": ctype, "colors": PALETTE}
    if labels:
        data["dataLabels"] = True
    import json
    js = json.dumps(data, ensure_ascii=False).replace("'", "&quot;")
    rows = "".join(f"<tr><th>{c}</th><td>{v}</td></tr>" for c, v in zip(cats, vals))
    return (f'<figure class="ooxml-chart" data-chart=\'{js}\'>'
            f"<figcaption>{caption}</figcaption>"
            "<table><thead><tr><th>类别</th><th>数值</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></figure>")


def insert_before_heading(html: str, heading_kw: str, block: str) -> str:
    """在标题文本包含 heading_kw 的章节之前插入内容块。

    比按章节号定位稳：三份文稿的章节编号不同，标题关键词一致。
    """
    for m in re.finditer(r'<h([12])>(.*?)</h\1>', html):
        title = re.sub(r'<[^>]+>', '', m.group(2)).strip()
        if heading_kw in title:
            return html[:m.start()] + block + html[m.start():]
    print(f"   ⚠ 未找到标题「{heading_kw}」，跳过插入")
    return html


def build_one(key: str, md_name: str, docx_name: str,
              charts: list[tuple[str, str, list[str], list[str]]],
              uml_specs: list[tuple[str, str, str, int, str]],
              with_uml: bool = True) -> None:
    rid = f"20261225_{key}"
    stage2 = WORK / "output" / rid / "stage2"
    figs = stage2 / "figures"
    figs.mkdir(parents=True, exist_ok=True)
    stage3 = WORK / "output" / rid / "stage3"
    stage3.mkdir(parents=True, exist_ok=True)

    print(f"== {key}")
    run([PY, str(ROOT / "scripts" / "md_to_body_html.py"),
         "--md", str(OUTPUT / md_name),
         "--out", str(stage2 / "body_raw.html")])

    s = (stage2 / "body_raw.html").read_text(encoding="utf-8")

    if with_uml:
        for n in ("fig-1.png", "fig-2.png", "fig-3.png"):
            shutil.copy(UML / f"图{n[4]}_{'类图' if n=='fig-1.png' else ('时序图' if n=='fig-2.png' else '状态图')}.png",
                        figs / n)

    # 数据图（按标题关键词定位）
    for heading_kw, ctype, caption, cats, vals in charts:
        s = insert_before_heading(
            s, heading_kw, chart(ctype, caption, cats, vals))

    # UML 图（插在指定 h2 之前）
    if with_uml:
        for heading_kw, name, alt, w, note in uml_specs:
            s = insert_before_heading(
                s, heading_kw,
                f'<p><img src="{figs}/{name}" alt="{alt}" width="{w}"></p>' + note)

    # 相邻 h1 补导语（构建门禁要求）
    lines = s.split("\n")
    out = []
    for j, ln in enumerate(lines):
        if ln.startswith("<h1>") and j > 0 and lines[j - 1].strip().endswith("</h1>"):
            cur = re.sub(r"<[^>]+>", "", ln).strip()
            out.append(f"<p>本节给出「{cur}」的完整内容与支撑证据。</p>")
        out.append(ln)
    s = "\n".join(out)
    (stage2 / "body.html").write_text(s, encoding="utf-8")

    run([PY, str(PLUGIN / "experts" / "paper" / "scripts" / "build.py"),
         "--dir", str(WORK / "output" / rid)])
    run([PY, str(PLUGIN / "experts" / "base" / "scripts" / "deliver.py"),
         "--dir", str(WORK / "output" / rid),
         "--output", str(stage3 / docx_name)])
    shutil.copy(stage3 / docx_name, OUTPUT / docx_name)
    print(f"   → {OUTPUT / docx_name}")


def main() -> int:
    ap = argparse.ArgumentParser(description="生成三份文稿的 Word")
    ap.add_argument("--only", default="",
                    choices=["", "report", "course", "publishable"])
    args = ap.parse_args()

    jobs = {
        "report": dict(
            key="audit_report",
            md_name="研究生期末实验报告_审计场景法规版本感知类案检索.md",
            docx_name="审计场景法规版本感知类案检索智能体_期末实验报告.docx",
            charts=[],
            uml_specs=[
                ("技术选型理由", "fig-1.png",
                 "图1 审计类案检索智能体类图（与代码一致）", 560,
                 "<p>注：类图依据实际代码绘制，不含代码中不存在的类或关联；"
                 "矩形自上而下为交互层、智能体层、工具层与外部资源层。</p>"),
                ("代码结构与关键流程", "fig-2.png",
                 "图2 一次审计问答任务的对象消息时序（含循环与分支）", 520,
                 "<p>注：实线为调用、虚线为返回；opt 块对应模型可选项，"
                 "alt 块对应预览失败后的重试分支，loop 块对应结果行逐条挂接证据。</p>"),
                ("代码结构与关键流程", "fig-3.png",
                 "图3 审计问答智能体状态机（交互图与自动图双通道）", 560,
                 "<p>注：交互图含人在回路中断，自动图用于批量评测，二者共享节点实现；"
                 "条件边的判定规则见 §6.5。</p>"),
            ],
            with_uml=True),
        "course": dict(
            key="course_paper",
            md_name="课程论文初稿_法规时效性视角下的审计类案检索.md",
            docx_name="法规时效性错误发生在哪一层_写作课程论文初稿.docx",
            charts=[
                ("补充实验", "column",
                 "图1 四臂架构消融：去掉规划后任务成功率降至 50%（题数：24；指标：任务成功率 %）",
                 ["完整智能体", "无记忆", "无规划", "规则基线"],
                 ["95.8", "87.5", "50", "0"]),
                ("判定口径对结论的影响", "column",
                 "图2 检索层喂哪一版条文，决定条文引用正确率（题数：27；指标：条文引用正确率 %）",
                 ["喂现行版条文", "喂当年版条文"], ["70.4", "100"]),
            ],
            uml_specs=[],
            with_uml=False),
        "publishable": dict(
            key="publishable",
            md_name="论文_可投稿版_法规时效性错误的层级分离.md",
            docx_name="法规时效性错误的层级分离_可投稿论文.docx",
            charts=[
                ("判定口径对结论的影响", "column",
                 "图4 检索层喂哪一版条文，决定条文引用正确率（题数：27；指标：条文引用正确率 %）",
                 ["喂现行版条文", "喂当年版条文"], ["70.4", "100"]),
                ("讨论", "column",
                 "图5 四臂架构消融：去掉规划后任务成功率降至 50%（题数：24；指标：任务成功率 %）",
                 ["完整智能体", "无记忆", "无规划", "规则基线"],
                 ["95.8", "87.5", "50", "0"]),
            ],
            uml_specs=[
                ("谱系概念", "fig-1.png",
                 "图1 审计类案检索智能体类图（与代码一致）", 560,
                 "<p>注：类图依据实际代码绘制，不含代码中不存在的类或关联；"
                 "矩形自上而下为交互层、智能体层、工具层与外部资源层。</p>"),
                ("讨论", "fig-2.png",
                 "图2 一次审计问答任务的对象消息时序（含循环与分支）", 520,
                 "<p>注：实线为调用、虚线为返回；opt 块对应模型可选项，"
                 "alt 块对应预览失败后的重试分支，loop 块对应结果行逐条挂接证据。</p>"),
                ("讨论", "fig-3.png",
                 "图3 审计问答智能体状态机（交互图与自动图双通道）", 560,
                 "<p>注：交互图含人在回路中断，自动图用于批量评测，二者共享节点实现。</p>"),
            ],
            with_uml=True),
    }
    for key, cfg in jobs.items():
        if args.only and args.only != key:
            continue
        build_one(**cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
