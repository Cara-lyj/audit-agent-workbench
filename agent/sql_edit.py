"""B 臂「人真的编辑 SQL」的可复现模拟。

设计原则（避免把模拟说成真人）：
- 只用人在界面上能看到的信息：问题文本、草稿 SQL、SQL 预览行；
  绝不读 gold 的 expect_cases / expect_tables。
- 编辑动作必须是确定性的、可审计的，用规则表达，不靠另一个模型拍脑袋。
- 因此这里的「编辑」是一个**下界模拟**：真人能做得更多，但至少这一类是
  可复现、可重复的；报告里必须如实写明。

当前实现的三类编辑：
1. 精确化：问题里点名了案例短名/当事人，而草稿还停在 LIKE 模糊检索 →
   把 WHERE 换成 c.id IN (...)。这是分析师看到预览为空时最典型的修正。
2. 补 LIMIT：模型生成的 SQL 没写 LIMIT → 补 LIMIT 20（只读白名单约束）。
3. 去 Markdown 围栏：模型常把 SQL 包在 ```sql 里 → 去掉围栏再执行。

对外主入口：
    edit_sql(draft_sql, question, router, preview_rows) -> (new_sql, edits: list[str])
"""
from __future__ import annotations

import re
from typing import Any, List, Sequence, Tuple

from .router import Router  # noqa: F401 - 类型注解用


def strip_fences(sql: str) -> str:
    """去掉模型输出常见的 ```sql / ``` 围栏与前后空白。"""
    s = (sql or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```\s*$", "", s)
    return s.strip()


def _literal(v: str) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _has_limit(sql: str) -> bool:
    return bool(re.search(r"\bLIMIT\b|\bFETCH\s+FIRST\b", sql, re.I))


def _replace_where(sql: str, new_where: str) -> str:
    """把最外层 WHERE 条件整体换掉，保留 ORDER BY / LIMIT 尾巴。"""
    m = re.search(r"\bWHERE\b", sql, re.I)
    if not m:
        return sql
    tail = re.search(r"\b(ORDER\s+BY|GROUP\s+BY|LIMIT|FETCH\s+FIRST)\b",
                     sql[m.end():], re.I)
    end = m.end() + tail.start() if tail else len(sql)
    return sql[:m.start()] + "WHERE " + new_where + " " + sql[end:]


def edit_sql(sql: str, question: str, router: Any,
             preview_rows: Sequence[dict[str, Any]] | None = None) -> Tuple[str, List[str]]:
    """返回 (编辑后 SQL, 编辑动作列表)——编辑列表为空表示人确认原样。"""
    edits: List[str] = []
    out = strip_fences(sql)
    if out != (sql or "").strip():
        edits.append("去掉 Markdown 代码围栏")

    q = (question or "").strip()
    # 1) 精确化：人看到问题里点名的案例，把模糊 LIKE 收敛为 id IN。
    #    用同一套实体识别器，输入只有问题文本（屏幕上可见），不读 gold。
    if re.search(r"\bLIKE\b", out, re.I) and "case_record" in out.lower():
        try:
            ids = router.match_cases(q) if hasattr(router, "match_cases") else []
        except Exception:  # noqa: BLE001 - 编辑模拟失败就保持原样
            ids = []
        if ids:
            vals = ", ".join(_literal(i) for i in ids[:6])
            out = _replace_where(out, f"c.id IN ({vals})")
            edits.append(f"按问题点名的案例把 LIKE 改为 id IN（{len(ids[:6])} 个）")

    # 2) 补只读上限：白名单要求 LIMIT，人看到无上限会补一个。
    if out and not _has_limit(out):
        out = out.rstrip().rstrip(";") + "\nLIMIT 20"
        edits.append("补 LIMIT 20（只读上限）")

    return out, edits
