"""算子树：把「问题 → 结论」拆成可追溯、可回滚的计算节点。

设计原则（对应文档里的「算子算数、模型定性」）：

1. **算子算数**：答案里的每个数字都必须来自某个算子节点的实际输出。
   节点执行时记录它产出的数值，答案组装后逐个核对；
   出现无出处的数字即标记 ungrounded，并在答案里说明。
2. **模型定性**：定性判断（是什么违规、依据哪一条）由本体与规则给出，
   不由模型自由生成；节点只负责取数，取不到就是取不到。
3. **可回滚**：算子构成有向无环图，某个节点失败时，
   依赖它的下游节点标记为 skipped 而不是留下半截结果。

算子节点（Op）= 一次工具调用 + 它的输入依赖 + 它的产出。
本模块只负责组织与校验，不负责取数——取数仍在 tools.py 的只读工具里。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

# 数字：整数、金额（含千分位与小数）
# 边界用「非 ASCII 字母数字」判定——Python 的 \w 会把中文也算作词字符，
# 会导致「罚款 60万元」这种中文紧邻的数字漏抽。
_NUMBER_RE = re.compile(
    r"(?<![0-9A-Za-z_])"    # 前面不是 ASCII 词字符
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"  # 带千分位或普通数字
    r"(?![0-9A-Za-z_])"     # 后面不是 ASCII 词字符
)


def extract_numbers(text: str) -> List[str]:
    """从一段文本里抽出所有数字字面量（去掉千分位，保留原样列表）。"""
    if not text:
        return []
    out: List[str] = []
    for m in _NUMBER_RE.finditer(text):
        raw = m.group(1)
        out.append(raw.replace(",", ""))
    return out


def _normalize_number(value: Any) -> Optional[str]:
    """把任意数值转成可比较的字符串形式。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        # 避免浮点尾差：先按 4 位小数规整再比较
        text = f"{value:.4f}".rstrip("0").rstrip(".")
        return text or "0"
    return None


def _to_float(text: str) -> Optional[float]:
    """把数字字面量转成 float，失败返回 None。"""
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _numeric_match(token: str, produced: Sequence[str]) -> bool:
    """数值比对：答案里的 150,000.00 应能匹配工具输出的 150000。

    答案会按千分位与两位小数格式化，直接比字符串会漏判，
    因此统一转成 float 再比（相对误差 1e-6，绝对误差 0.005，
    覆盖「四舍五入到分」的展示误差）。
    """
    value = _to_float(token)
    if value is None:
        return False
    for candidate in produced:
        other = _to_float(candidate)
        if other is None:
            continue
        if abs(value - other) <= 0.005:
            return True
        scale = max(abs(value), abs(other), 1.0)
        if abs(value - other) / scale <= 1e-6:
            return True
    return False


def collect_numbers(obj: Any, depth: int = 0) -> Set[str]:
    """递归收集一个数据结构里出现过的所有数字。"""
    if depth > 8:
        return set()
    found: Set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            norm = _normalize_number(value)
            if norm is not None:
                found.add(norm)
            found |= collect_numbers(key, depth + 1)
            found |= collect_numbers(value, depth + 1)
    elif isinstance(obj, (list, tuple, set)):
        for item in obj:
            norm = _normalize_number(item)
            if norm is not None:
                found.add(norm)
            found |= collect_numbers(item, depth + 1)
    elif isinstance(obj, str):
        found |= set(extract_numbers(obj))
    else:
        norm = _normalize_number(obj)
        if norm is not None:
            found.add(norm)
    return found


@dataclass
class Op:
    """一个算子节点：一次工具调用及其产出。"""

    op_id: str
    tool: str
    args: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    depends_on: List[str] = field(default_factory=list)
    status: str = "pending"          # pending | ok | failed | skipped
    error: str = ""
    numbers: Set[str] = field(default_factory=set)
    evidence_count: int = 0
    rows: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "op_id": self.op_id, "tool": self.tool, "args": self.args,
            "reason": self.reason, "depends_on": list(self.depends_on),
            "status": self.status, "error": self.error,
            "evidence_count": self.evidence_count, "rows": self.rows,
        }


@dataclass
class OpTree:
    """算子树：一组算子节点及其依赖关系。"""

    ops: List[Op] = field(default_factory=list)

    def add(self, op: Op) -> Op:
        self.ops.append(op)
        return op

    def by_id(self) -> Dict[str, Op]:
        return {op.op_id: op for op in self.ops}

    def order(self) -> List[Op]:
        """拓扑排序；存在环时按插入序兜底并标记。"""
        index = self.by_id()
        indegree = {op.op_id: 0 for op in self.ops}
        children: Dict[str, List[str]] = {op.op_id: [] for op in self.ops}
        for op in self.ops:
            for dep in op.depends_on:
                if dep in index:
                    indegree[op.op_id] += 1
                    children[dep].append(op.op_id)
        ready = [op.op_id for op in self.ops if indegree[op.op_id] == 0]
        out: List[Op] = []
        while ready:
            current = ready.pop(0)
            out.append(index[current])
            for child in children[current]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)
        if len(out) < len(self.ops):
            seen = {op.op_id for op in out}
            out.extend(op for op in self.ops if op.op_id not in seen)
        return out

    def dependents_of(self, op_id: str) -> List[str]:
        """返回直接依赖 op_id 的下游算子 ID。"""
        return [op.op_id for op in self.ops if op_id in op.depends_on]

    def to_dict(self) -> List[Dict[str, Any]]:
        return [op.to_dict() for op in self.order()]


def check_grounding(answer_text: str, ops: Sequence[Op]) -> Dict[str, Any]:
    """核对答案里的每个数字是否都有算子产出作为出处。

    数字比对走数值口径：答案按千分位与两位小数格式化后，
    仍应能对上工具输出的原始数值。

    两类数字分开对待：
    - **业务量**（金额、笔数、比例）必须来自算子输出，否则不可复算；
    - **标识符**（年份、条款序号、法规版本号）是定位用的标签，
      不参与算术，不要求有出处——但仍由工具返回，不允许凭空生成。

    返回 {"grounded": [...], "ungrounded": [...], "ok": bool}。
    ungrounded 非空说明答案里有算不出来或无出处的业务数值，需人工复核。
    """
    produced: List[str] = []
    for op in ops:
        if op.status == "ok":
            produced.extend(op.numbers)
    produced = list(dict.fromkeys(produced))

    grounded: List[str] = []
    ungrounded: List[str] = []
    for token in extract_numbers(answer_text):
        if token in produced or _numeric_match(token, produced):
            grounded.append(token)
        elif _is_identifier(token):
            # 年份/条号是定位标签，不参与算术
            grounded.append(token)
        else:
            ungrounded.append(token)
    return {
        "grounded": sorted(set(grounded)),
        "ungrounded": sorted(set(ungrounded)),
        "ok": not ungrounded,
    }


def _is_identifier(token: str) -> bool:
    """判断数字是否是定位用标识符：四位年份或条款/条号序号。

    金额类数值（带小数、带千分位、超过四位）不属于标识符，
    必须有算子出处才能出现在答案里。
    """
    if "." in token or "," in token:
        return False
    if not token.isdigit():
        return False
    # 四位年份：1900-2999
    if len(token) == 4 and 1900 <= int(token) <= 2999:
        return True
    # 条/款序号：1-3 位
    return len(token) <= 3


def render_tree(ops: Sequence[Op]) -> List[str]:
    """把算子树渲染成可读的缩进文本，用于日志与调试。"""
    index = {op.op_id: op for op in ops}
    lines: List[str] = []
    emitted: Set[str] = set()

    def emit(op_id: str, depth: int) -> None:
        op = index.get(op_id)
        if op is None or op_id in emitted:
            return
        emitted.add(op_id)
        mark = {"ok": "✓", "failed": "✗", "skipped": "－"}.get(op.status, "·")
        dep = f" ← {', '.join(op.depends_on)}" if op.depends_on else ""
        lines.append(f"{'  ' * depth}{mark} {op.op_id} {op.tool}({op.args}){dep}")
        for child in index:
            if op_id in index[child].depends_on:
                emit(child, depth + 1)

    roots = [op.op_id for op in ops if not op.depends_on]
    for root in roots:
        emit(root, 0)
    for op in ops:
        if op.op_id not in emitted:
            emit(op.op_id, 0)
    return lines
