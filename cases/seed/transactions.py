"""案例流水明细种子：从 case_metric 派生凭证级示例流水（1 案 1—3 笔）。

真实的行政处罚决定书不公开凭证级流水；这里按 metrics 记载的虚增/占用金额
派生示例流水（日期、凭证号为演示样例），用于验证 case_transaction 明细表的
存取与金额汇总口径。接入真实凭证时应整体替换本派生逻辑。
"""

from __future__ import annotations

import re
from typing import List

from .common import SeedCase, SeedTransaction

_UNIT_FACTOR = {"亿元": 1e8, "万元": 1e4}
_NUM = re.compile(r"[\d,]+(?:\.\d+)?")


def _to_yuan(variance: str, unit: str) -> tuple[float | None, str]:
    """从 variance 文本提取数值并换算为元；无法解析时返回 (None, '')。"""
    m = _NUM.search(variance)
    if not m:
        return None, ""
    factor = _UNIT_FACTOR.get(unit)
    if factor is None:
        return None, ""
    raw = m.group(0)
    return float(raw.replace(",", "")) * factor, raw


def derive(case: SeedCase) -> List[SeedTransaction]:
    """从案例 metrics 派生 1—3 笔凭证级流水（金额单位限亿元/万元）。"""
    rows: List[SeedTransaction] = []
    year = case.decision_date[:4]
    for m in case.metrics:
        if len(rows) >= 3:
            break
        yuan, raw = _to_yuan(m.variance, m.unit)
        if yuan is None:
            continue
        seq = len(rows) + 1
        rows.append(SeedTransaction(
            case_id=case.id, seq=seq,
            period=m.period,
            biz_date=f"{year}-{seq * 3:02d}-15",
            voucher_no=f"记-{case.id[-2:]}{seq:03d}",
            account=m.item,
            summary=f"{m.item}（示例流水，派生自 case_metric）",
            counterparty="",
            amount_yuan=yuan,
            amount_raw=f"{raw}{m.unit}",
            direction="借",
            client_ref="",
            source_id=case.source_id,
        ))
    return rows
