"""Markdown → 学术论文语义 HTML 转换器（两份文稿共用）。

用途：把 `experiments/results/*.md` 转成 docx 构建流程所需的 `body.html`。
与手写 HTML 相比，从 md 生成可保证**文稿与 Word 始终一致**，
md 一改，重跑本脚本即可重新出稿。

用法：
    python scripts/md_to_body_html.py --md <路径> --out <body.html> [--figures <目录>]
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path


def inline(t: str) -> str:
    """行内标记转换：粗体 / 斜体 / 代码 / 上标引用。"""
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"<em>\1</em>", t)
    t = re.sub(r"`([^`]+?)`", r"<em>\1</em>", t)
    t = re.sub(r"\[(\d+)\]", r"<sup>[\1]</sup>", t)
    t = t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for a, b in (("&lt;strong&gt;", "<strong>"), ("&lt;/strong&gt;", "</strong>"),
                 ("&lt;em&gt;", "<em>"), ("&lt;/em&gt;", "</em>"),
                 ("&lt;sup&gt;", "<sup>"), ("&lt;/sup&gt;", "</sup>")):
        t = t.replace(a, b)
    return t


def md_to_html(md: str, figures_dir: str = "") -> str:
    """把 Markdown 转成语义 HTML（h1 章 / h2 节 / p / table / blockquote / pre）。"""
    out: List[str] = []
    para: List[str] = []

    def flush() -> None:
        if para:
            txt = " ".join(x.strip() for x in para).strip()
            if txt:
                out.append(f"<p>{inline(txt)}</p>")
            para.clear()

    lines = md.split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i]
        st = ln.strip()

        if st.startswith("```"):
            flush()
            i += 1
            buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i].rstrip())
                i += 1
            i += 1
            out.append("<pre><code>" + inline("\n".join(buf)) + "</code></pre>")
            continue

        if st.startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(lines[i].strip())
                i += 1
            cells = [[c.strip() for c in r.strip("|").split("|")] for r in rows]
            cells = [c for c in cells
                     if not all(re.fullmatch(r":?-{2,}:?", x) for x in c)]
            if not cells:
                continue
            ncol = len(cells[0])
            out.append("<table><thead><tr>"
                       + "".join(f"<th>{inline(c)}</th>" for c in cells[0])
                       + "</tr></thead><tbody>")
            for r in cells[1:]:
                r = (r + [""] * ncol)[:ncol]
                out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r)
                           + "</tr>")
            out.append("</tbody></table>")
            continue

        if st.startswith("### "):
            flush()
            out.append(f"<h3>{inline(st[4:].strip())}</h3>")
            i += 1
            continue
        if st.startswith("## "):
            flush()
            out.append(f"<h2>{inline(st[3:].strip())}</h2>")
            i += 1
            continue
        if st.startswith("# "):
            flush()
            i += 1
            continue

        if st.startswith(">"):
            flush()
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip().lstrip(">").strip())
                i += 1
            txt = " ".join(x for x in buf if x)
            if txt:
                out.append(f"<blockquote><p>{inline(txt)}</p></blockquote>")
            continue

        # 图片：![]() → <img>
        m_img = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", st)
        if m_img:
            flush()
            alt, src = m_img.group(1), m_img.group(2)
            if figures_dir and not src.startswith("http"):
                src = f"{figures_dir}/{src}"
            out.append(f'<p><img src="{src}" alt="{alt}" width="560"></p>')
            i += 1
            continue

        if not st:
            flush()
            i += 1
            continue

        para.append(st)
        i += 1
    flush()
    return "\n".join(out)


def normalize_levels(html: str) -> str:
    """md 的 ## 是章（h1）、### 是节（h2）；本函数按编号特征再校准一次。

    章标题形如「1 引言」「7 实验结果与分析」；节标题形如「6.5 xxx」。
    """
    html = html.replace("<h3>", "<h2>").replace("</h3>", "</h2>")
    html = html.replace("<h2>", "<h1>").replace("</h2>", "</h1>")
    out = []
    for ln in html.split("\n"):
        m = re.match(r"<h1>(.*?)</h1>", ln)
        if m:
            t = m.group(1)
            if re.match(r"^\d+\.\d+\s", t):
                ln = f"<h2>{t}</h2>"
            elif re.match(r"^\d+\s", t):
                ln = f"<h1>{t}</h1>"
            else:
                # 无编号的顶级标题（摘要 / 参考文献 / 附录）也作章
                ln = f"<h1>{t}</h1>"
        out.append(ln)
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="Markdown → body.html")
    ap.add_argument("--md", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--figures", default="")
    args = ap.parse_args()
    md = Path(args.md).read_text(encoding="utf-8")
    html = normalize_levels(md_to_html(md, args.figures))
    Path(args.out).write_text(html, encoding="utf-8")
    print(f"生成 {args.out}：h1={html.count('<h1>')} h2={html.count('<h2>')} "
          f"p={html.count('<p>')} table={html.count('<table>')} "
          f"img={html.count('<img')} pre={html.count('<pre>')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
