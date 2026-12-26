"""论文查重自查：句级重复检测 + 自我重复检测 + 引文标注覆盖率。

用途：在把论文交给学校查重系统之前，先做一次本地自查，
提前发现"同一段话在文中重复出现"或"与本项目其它文档高度重合"的位置。

注意：本工具**不能替代**知网/万方/Turnitin 的正式查重。
它只能检测三类可自查的问题：
  1. 论文内部的自重复（同一表述在文中出现多次）；
  2. 与本项目已有文档的重合（自己的旧草稿、README、实验报告）；
  3. 未标注来源的事实性表述（可能构成无引文使用）。

用法：
    python evaluation/plagiarism_selfcheck.py                 # 全部论文
    python evaluation/plagiarism_selfcheck.py <文件路径> ...   # 指定文件
    python evaluation/plagiarism_selfcheck.py --json          # 机读输出
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "experiments" / "results"

# 论文候选（按用户提交顺序）
PAPERS = [
    RESULTS / "研究生期末实验报告_审计场景法规版本感知类案检索.md",
    RESULTS / "课程论文初稿_法规时效性视角下的审计类案检索.md",
    RESULTS / "论文_可投稿版_法规时效性错误的层级分离.md",
]

# 用于自我重复比对的本项目已有文档（这些是我们自己的文字，同样计入查重）
CORPUS_DIRS = [ROOT / "docs", RESULTS, ROOT / "README.md"]

# 中文句读切分
_SENT_SPLIT = re.compile(r"[。！？；\n]+")
# 归一化：去掉标点与空白，只留实词字符
_NOISE = re.compile(r"[\s，。！？；：、（）()《》“”\"'‘’【】\[\]—\-·|｜,.;:!?\"'/\\]+")

# 自重复判定阈值：同一句归一化后长度 ≥ 该值且出现 ≥ 2 次
MIN_REPEAT_LEN = 12


def normalize(text: str) -> str:
    return _NOISE.sub("", text or "")


def split_sentences(text: str) -> List[Tuple[int, str]]:
    """返回 (行号, 句子)。行号按原文 1-based 计。"""
    out: List[Tuple[int, str]] = []
    for lineno, line in enumerate((text or "").splitlines(), start=1):
        if line.strip().startswith("|") or line.strip().startswith("```"):
            continue          # 表格与代码块另计
        for s in _SENT_SPLIT.split(line):
            s = s.strip()
            if s:
                out.append((lineno, s))
    return out


def internal_repeats(text: str) -> List[Dict[str, object]]:
    """论文内部的自重复句子。"""
    seen: Dict[str, List[int]] = defaultdict(list)
    for lineno, s in split_sentences(text):
        key = normalize(s)
        if len(key) >= MIN_REPEAT_LEN:
            seen[key].append(lineno)
    out = []
    for key, lines in seen.items():
        if len(lines) > 1:
            out.append({"sentence": key[:80], "lines": lines, "count": len(lines)})
    return sorted(out, key=lambda x: -x["count"])


def corpus_ngrams(exclude: Path | None = None) -> Dict[str, str]:
    """本项目已有文档的 12-gram 指纹库，用于检出自我重复。

    必须排除**被检文件自身** —— 否则论文会与自己的指纹 100% 匹配，
    报出大量无意义的"自我重合"。
    """
    exclude_name = exclude.name if exclude else None
    grams: Dict[str, str] = {}
    for d in CORPUS_DIRS:
        paths = [d] if d.is_file() else list(d.glob("*.md"))
        for p in paths:
            if exclude_name and p.name == exclude_name:
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except Exception:
                continue
            for _lineno, s in split_sentences(text):
                key = normalize(s)
                if len(key) < 20:
                    continue
                for i in range(len(key) - 11):
                    g = key[i:i + 12]
                    if g not in grams:
                        grams[g] = p.name
    return grams


def self_overlap(text: str, grams: Dict[str, str]) -> List[Dict[str, object]]:
    """与本项目已有文档的重合（排除本文件自身）。"""
    hits: List[Dict[str, object]] = []
    for lineno, s in split_sentences(text):
        key = normalize(s)
        if len(key) < 20:
            continue
        matched = 0
        srcs = set()
        for i in range(len(key) - 11):
            g = key[i:i + 12]
            src = grams.get(g)
            if src:
                matched += 1
                srcs.add(src)
        total = max(1, len(key) - 11)
        ratio = matched / total
        if ratio >= 0.5 and srcs:
            hits.append({"line": lineno, "ratio": round(ratio, 3),
                         "sources": sorted(srcs)[:3],
                         "text": s[:70]})
    return hits


# 需要引文支撑的事实性表述模式（命中即提示核对是否已标注来源）
FACT_PATTERNS = [
    (re.compile(r"\d{4}[-—]\d{4}"), "含年份区间的事实"),
    (re.compile(r"\d[\d,\.]*\s*(?:万|亿|%)"), "含数量/比例的事实"),
    (re.compile(r"arXiv[:\s]*\d{4}\.\d{4,}"), "外部预印本引用"),
    (re.compile(r"(?:Wilson|McNemar)[^。]{0,20}p\s*[=<>]"), "统计检验结果"),
]


def uncited_facts(text: str) -> List[Dict[str, object]]:
    """命中事实模式但所在段落既无引文标记也无"本文实测"标注的段落。

    引文可置于句末（形如 "…为 0%[1]"）或句内，
    故检测范围取**整段**而非固定字数窗口。
    """
    out = []
    for para in re.split(r"\n\s*\n", text or ""):
        if para.strip().startswith("|") or para.strip().startswith("```"):
            continue
        has_ref = bool(re.search(r"\[\d+\]|arXiv|本文|实测|本研究|库中|数据由|文献|综述|基准",
                                 para))
        if has_ref:
            continue
        for m in _SENT_SPLIT.split(para):
            s = m.strip()
            if not s:
                continue
            for pat, kind in FACT_PATTERNS:
                if pat.search(s):
                    out.append({"kind": kind, "text": s[:70]})
                    break
    return out


def stats(text: str) -> Dict[str, object]:
    body = re.sub(r"```.*?```", "", text, flags=re.S)
    cn = len(re.findall(r"[\u4e00-\u9fff]", body))
    en = len(re.findall(r"[A-Za-z]+", body))
    return {
        "chars_cn": cn,
        "words_en": en,
        "total_estimated": cn + en,
        "lines": len(text.splitlines()),
        "references": len(re.findall(r"^\[\d+\]", text, flags=re.M)),
    }


def check(path: Path) -> Dict[str, object]:
    text = path.read_text(encoding="utf-8")
    # 指纹库排除被检文件自身，否则会与自己的指纹 100% 匹配
    grams = corpus_ngrams(exclude=path)
    return {
        "file": path.name,
        "stats": stats(text),
        "internal_repeats": internal_repeats(text),
        "self_overlap": self_overlap(text, grams),
        "uncited_facts": uncited_facts(text),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="*", help="指定文件；缺省为内置论文列表")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    paths = [Path(p) for p in args.files] if args.files else list(PAPERS)
    paths = [p for p in paths if p.exists()]
    if not paths:
        print("没有可检查的文件")
        return 1

    reports = [check(p) for p in paths]

    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
        return 0

    for rep in reports:
        st = rep["stats"]
        print("=" * 72)
        print(f"文件：{rep['file']}")
        print(f"  中文字符 {st['chars_cn']}  英文词 {st['words_en']}  "
              f"估算总字数 {st['total_estimated']}  参考文献 {st['references']} 条")
        ir = rep["internal_repeats"]
        print(f"  内部自重复：{len(ir)} 处")
        for x in ir[:6]:
            print(f"    L{x['lines']} ×{x['count']}：{x['sentence']}…")
        so = rep["self_overlap"]
        print(f"  与本项目已有文档重合（≥50% 片段）：{len(so)} 处")
        for x in so[:6]:
            print(f"    L{x['line']} {x['ratio']:.0%} ← {', '.join(x['sources'])}")
            print(f"      {x['text']}…")
        uf = rep["uncited_facts"]
        print(f"  事实性表述需核对引文：{len(uf)} 处")
        for x in uf[:6]:
            loc = f"L{x['line']} " if 'line' in x else ""
            print(f"    {loc}[{x['kind']}] {x['text']}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
