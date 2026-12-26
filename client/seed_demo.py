"""客户库演示数据（甲方账的样例批次）。

数据来源：client/sample_data.py 生成的同一份虚构数据集——2 家公司 × 4 个会计年度。
本模块只负责把这批「通用凭证明细」走 client/ingest.py 的清洗路径落到 dwd_transaction，
与三张业务表（预算条目 / 预算使用明细 / 问题流水）来自同一份生成器，
保证演示链路与 Excel 接入链路的口径、主体、年份完全一致。

注意：数据为虚构主体，不对应任何真实公司。
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from client.sample_data import build_dataset

BATCH_ID = "SAMPLE-BUDGET-2022-2025"
SOURCE_SYSTEM = "用友-U8"
SOURCE_NAME = "预算执行与费用报销_2022-2025.json"


def _rows() -> List[Dict[str, Any]]:
    ds = build_dataset()
    return list(ds.dwd_rows)


ROWS: List[Dict[str, Any]] = _rows()

BATCHES: List[Tuple[str, str, str, List[Dict[str, Any]]]] = [
    (BATCH_ID, SOURCE_SYSTEM, SOURCE_NAME, ROWS),
]
