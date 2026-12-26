"""本体自进化：从数据里发现新术语（借鉴 EvoOntology 的 Content Layer）。

现在 agent/ontology.py 的术语与映射是手写的——加了新案例、接了真实客户数据后，
总会出现「库里已经这么叫，但本体不认识」的词。本模块从库里自动发现候选术语，
供人工确认后并入 ontology.py。

发现方法（不依赖大模型，纯统计）：
    1. 案例共现：从 case_record 的 audit_area / scheme / case_summary 里抽取
       高频业务词对，找出同时出现在多个案例里的高频搭配；
    2. 标签共现：从 entity_tag 里统计两个标签值共同出现的频次，
       组合出现且频次高的标签对，往往对应新的语义分类维度；
    3. 主体类型词：从 party / violating_company 的名称模式里识别新的主体类型。

输出是候选清单，不是自动改本体——本体的变更必须有人确认，
否则模型会自己造出无法追溯的术语。
"""

from __future__ import annotations

import re
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 中文停用词与业务通用词：出现在几乎所有案例里，没有区分度
_STOP = {
    "公司", "企业", "本所", "会计师", "事务所", "证券", "公司", "情况", "问题",
    "相关", "进行", "以及", "根据", "按照", "对其", "进行核查", "发现", "存在",
    "万元", "亿元", "人民币", "元", "年度", "报告", "监管", "处罚", "决定书",
    "审计", "年度财务", "财务报表", "会计", "同时", "认为", "导致", "上述",
    "股份有限公司", "有限公司", "集团", "控股", "子公司", "以及其",
}

# 业务词候选：这些是审计定性问题里真正有区分度的词
_TERM_PATTERN = re.compile(r"[一-鿿]{2,8}")

# 已在本体的术语别名（避免重复建议）
def _existing_aliases() -> set:
    from agent.ontology import TAG_ALIASES, TERMS
    aliases = set(TAG_ALIASES.keys())
    for t in TERMS:
        aliases.update(t.aliases)
    return aliases


@dataclass(frozen=True)
class Candidate:
    """一个候选术语。"""
    term: str
    kind: str            # case_term（案例用词） / tag_pair（标签共现） / subject（主体类型）
    count: int           # 出现案例数 / 共现频次
    examples: Tuple[str, ...] = ()   # 出现该词的案例标题
    suggestion: str = ""  # 建议的本体动作


def discover_case_terms(conn: sqlite3.Connection,
                        min_cases: int = 2, top_n: int = 30) -> List[Candidate]:
    """从案例案情里找高频业务词——这些是候选的"问题类型"术语。"""
    rows = conn.execute(
        "SELECT id, title, audit_area, scheme, case_summary FROM case_record"
    ).fetchall()
    doc_words: List[Tuple[str, set]] = []
    for r in rows:
        cid, title, area, scheme, summary = r[0], r[1], r[2], r[3], r[4]
        text = " ".join(x or "" for x in (area, scheme, summary))
        words = {w for w in _TERM_PATTERN.findall(text)
                 if w not in _STOP and len(w) >= 3}
        doc_words.append((cid, words))

    counter: Counter = Counter()
    examples: Dict[str, List[str]] = {}
    for cid, words in doc_words:
        for w in words:
            counter[w] += 1
            examples.setdefault(w, []).append(cid)

    existing = _existing_aliases()
    out = []
    for word, n in counter.most_common(top_n * 3):
        if n < min_cases or word in existing:
            continue
        out.append(Candidate(
            term=word, kind="case_term", count=n,
            examples=tuple(examples[word][:3]),
            suggestion=f"考虑加入 TERMS 的「问题类型」类（如 T_REVENUE/T_CASH）"))
        if len(out) >= top_n:
            break
    return out


def discover_tag_cooccurrence(conn: sqlite3.Connection,
                              min_count: int = 2) -> List[Candidate]:
    """标签共现：两个标签值常一起出现，往往说明存在新的分类维度。"""
    rows = conn.execute(
        "SELECT target_id, value_id FROM entity_tag WHERE target_type='case'"
    ).fetchall()
    by_case: Dict[str, List[str]] = {}
    for target_id, value_id in rows:
        by_case.setdefault(target_id, []).append(value_id)

    pair_counter: Counter = Counter()
    for values in by_case.values():
        uniq = sorted(set(values))
        for i in range(len(uniq)):
            for j in range(i + 1, len(uniq)):
                pair_counter[(uniq[i], uniq[j])] += 1

    out = []
    for (a, b), n in pair_counter.most_common():
        if n < min_count:
            continue
        out.append(Candidate(
            term=f"{a} × {b}", kind="tag_pair", count=n,
            suggestion="检查是否需要新增维度，或这两个标签本就该互斥"))
    return out


def discover_subject_types(conn: sqlite3.Connection) -> List[Candidate]:
    """主体类型：从 party 名称模式里识别库里出现但词表没有的主体类型。"""
    rows = conn.execute(
        "SELECT party, violating_company FROM case_record"
    ).fetchall()
    patterns = [
        ("会计师事务所", "事务所"), ("审计师事务", "事务所"),
        ("股份有限公司", "上市公司"), ("有限公司", "非上市公司"),
    ]
    counts: Counter = Counter()
    for party, company in rows:
        text = f"{party or ''} {company or ''}"
        for needle, label in patterns:
            if needle in text:
                counts[label] += 1
    known = {"事务所", "上市公司", "自然人"}
    return [
        Candidate(term=t, kind="subject", count=n,
                  suggestion="补进 subject_types 规则维度的取值域")
        for t, n in counts.most_common() if t not in known
    ]


def discover_all(db_path: str | Path | None = None) -> Dict[str, List[Candidate]]:
    """跑一遍全部发现器，返回分类结果。"""
    from db.config import db_path as _db_path
    path = Path(db_path) if db_path else _db_path("internal")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return {
            "case_term": discover_case_terms(conn),
            "tag_pair": discover_tag_cooccurrence(conn),
            "subject": discover_subject_types(conn),
        }
    finally:
        conn.close()


def main() -> int:
    results = discover_all()
    print("=== 本体自进化：候选术语（需人工确认后并入 ontology.py）===\n")
    for kind, items in results.items():
        print(f"[{kind}] {len(items)} 项")
        for c in items[:12]:
            ex = ("｜例：" + "、".join(c.examples)) if c.examples else ""
            print(f"  {c.term:<28s} 出现 {c.count:>3d} 次{ex}")
            print(f"      建议：{c.suggestion}")
        print()
    print("提示：本模块只产出候选，不自动改本体——避免模型造出无法追溯的术语。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
