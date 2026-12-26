# 业务库（数据集市）DWD 单层说明

## 两个库，不要混

| 账户 | 文件 | 存什么 | 谁写入 |
|---|---|---|---|
| `internal` 内部库 | `db/audit_internal.db` | 往期案例（3NF：主表 + 流水/指标/证据/定性/处罚从表）、法规版本与法条、标签（14 张普通表 + 1 张 FTS 虚拟表，无兼容视图） | 我们的种子，`python scripts/build_db.py` 重建 |
| `client` 客户库 | `db/audit_client.db` | 甲方业务数据，**当前为空** | 甲方数据，经 `client/ingest.py` 接入 |

两个库是两个独立账户/连接，地址统一在 `db/config.py` 配置，代码不写死路径。物理隔离，互不写入。客户库只建 DWD 单层（原 ODS/DWD 两层已简化为单层，原始行全文保留在每行 `extra_json._raw`），不做 DWS / ADS。

重建：`python scripts/build_db.py`（两个都建）或 `python scripts/build_db.py client`（只建客户库）。

## DWD 层是什么

- `dwd_transaction`：一行一条业务记录，公共字段铺开（主体、统一社会信用代码、期间、业务日期、科目、金额数值、业务类型、对手方、凭证号）
- 批次来源信息（`batch_id` / `source_system` / `source_name`）直接冗余在行上，不设批次表
- 甲方其余字段放 `extra_json`，原始行全文放 `extra_json._raw`，一字不改、不丢信息
- `quality_flag` 标记 `ok` / `amount_missing` / `field_missing`

## 怎么接甲方数据

字段名不同时，改 `client/ingest.py` 的 `FIELD_MAP`，清洗逻辑不用动。

```python
from client.ingest import ingest

report = ingest(
    db_path="db/audit_client.db",
    batch_id="CLIENT-A-2026Q1",      # 批次唯一，重复接入会被拒绝
    source_system="用友-U8",
    source_name="凭证明细_2026Q1.json",
    rows=[{"公司": "某某科技", "期间": "2026-03", "金额": "1,234.56", ...}],
)
```

金额支持千分位、货币符号、括号负数，统一转成「元」数值。解析失败的记录保留并打 `amount_missing` 标记，该行金额为 NULL。整批事务，失败全回滚。

## 金额查询 SQL

只查 DWD 层（`dwd_transaction`）。

```python
from client.query import MartQuery

q = MartQuery("db/audit_client.db")
hits = q.amount(entity_name="某某科技", period_from="2026-01",
                period_to="2026-03", min_amount=100000.0)
total = q.amount_sum(entity_name="某某科技")
trace = q.trace_to_raw(hits[0]["id"])   # 取回甲方原始行（extra_json._raw）
```

SQL 模板在 `client/query.py` 的 `AMOUNT_SQL`，全部条件用绑定参数，不拼接字符串。

## 为什么不在案例库里查金额

历史案例库只有 `amount_text`（处罚文书原文），不是可计算的业务明细；它回答的是「过去类似案件怎么定性」，不是「甲方这笔账有多少」。两者用途不同，查询引擎也不同。

案例的凭证级明细在内部库 `case_transaction` 表（1 案多笔，示例流水由 metrics 派生），与客户库 `dwd_transaction` 字段对齐，靠 `client_ref` 逻辑回指（跨库不做外键）。

## 构建与验证

```
python scripts/build_db.py client                # 重建客户库（默认带演示数据，统一入口）
python scripts/build_db.py client --empty-client  # 只建空表（接入甲方数据前用）
python client/build_db.py --check-only   # 只校验结构（确认无 ODS/DWS/ADS）
python tests/run_all.py                  # 全量
```
