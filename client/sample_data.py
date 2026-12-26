#!/usr/bin/env python3
"""虚构测试数据生成器：2 家公司 × 4 个会计年度 × 三张业务 Excel。

设计目标（对应「不要碎片化」这条要求）：
    1. 主体只有 2 家，每家 4 年连续数据，主体隔离可直接验证；
    2. 每一类问题都能从「预算条目 + 预算使用明细」独立复算，不是凭空贴标签：
         超预算使用 —— 该主体该预算条目累计列支 > 核定额度（问题金额=临界凭证金额）
         跨科目列支 —— 凭证费用科目 ≠ 所挂预算条目的预算科目，且该科目当年**有**预算
         无预算支出 —— 凭证费用科目在该主体当年**无任何**预算条目
         重复报销   —— 同主体、同对手方、同金额、同科目、同事由出现两张不同凭证
    3. 问题金额一律等于所涉凭证金额（不再是合成的等差数列）；
    4. 客户内部制度口径逐年演进（2022→2025 版），「当年适用口径」随发生年份变化，
       「现行口径」统一到 2025 版，口径演变逐条写明中间变化 —— 这是复盘的核心；
    5. 预算科目逐年调整（新增/撤销），使「某科目当年有没有预算」成为可判定的事实。

依赖：只用 Python 标准库写 xlsx（zipfile + XML），不引入 openpyxl。

用法：
    python client/sample_data.py --out 测试数据
    python client/sample_data.py --out 测试数据 --print-summary
"""
from __future__ import annotations

import argparse
import json
import random
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

# ---------------------------------------------------------------------------
# 基础设定
# ---------------------------------------------------------------------------

YEARS: Tuple[int, ...] = (2022, 2023, 2024, 2025)
CURRENT_RULE_YEAR = 2025

EXCEL_EPOCH = date(1899, 12, 30)   # Excel 1900 日期系统基准，与 ingest_excel.excel_date 一致


@dataclass(frozen=True)
class Company:
    name: str
    code: str
    depts: Tuple[str, ...]
    handlers: Tuple[str, ...]
    approvers: Tuple[str, ...]
    counterparties: Tuple[str, ...]
    # 年度 → 该年度下达预算的科目（无预算科目不在其中）
    budget_accounts: Dict[int, Tuple[str, ...]]
    # 年度 → 当年没有任何预算条目的科目（用于构造「无预算支出」）
    no_budget_account: Dict[int, str]
    # 年度 → 该年度被撤销、之前有预算的科目（用于构造「跨科目列支」）
    revoked_account: Dict[int, str]


COMPANIES: Tuple[Company, ...] = (
    Company(
        name="第一工程公司",
        code="91610000MA01DEMO1X",
        depts=("行政部", "财务部", "工程部", "物资部"),
        handlers=("张伟", "李强", "王敏", "赵磊"),
        approvers=("陈主任", "刘经理", "周总"),
        counterparties=("华远办公设备有限公司", "中通物流有限公司",
                        "恒信工程材料有限公司", "安捷商务服务有限公司",
                        "天成机电设备有限公司"),
        budget_accounts={
            2022: ("办公费", "差旅费", "业务招待费", "工程物资费"),
            2023: ("办公费", "差旅费", "业务招待费", "工程物资费"),
            2024: ("办公费", "差旅费", "工程物资费", "劳务费"),
            2025: ("办公费", "差旅费", "工程物资费", "劳务费"),
        },
        no_budget_account={2022: "车辆运行费", 2023: "咨询服务费",
                           2024: "业务招待费", 2025: "培训费"},
        revoked_account={2022: "", 2023: "", 2024: "业务招待费", 2025: ""},
    ),
    Company(
        name="第二工程公司",
        code="91620000MA02DEMO2Y",
        depts=("综合办公室", "财务部", "项目管理部", "设备管理部"),
        handlers=("孙倩", "周涛", "吴刚", "郑霞"),
        approvers=("赵主管", "钱总", "孙经理"),
        counterparties=("润达办公用品有限公司", "远航运输有限公司",
                        "博诚设备租赁有限公司", "新元咨询服务有限公司",
                        "金桥工程材料有限公司"),
        budget_accounts={
            2022: ("办公费", "差旅费", "咨询服务费", "设备租赁费"),
            2023: ("办公费", "差旅费", "咨询服务费", "设备租赁费"),
            2024: ("办公费", "差旅费", "咨询服务费", "劳务费"),
            2025: ("办公费", "差旅费", "设备租赁费", "劳务费"),
        },
        no_budget_account={2022: "业务招待费", 2023: "设备维修费",
                           2024: "设备租赁费", 2025: "培训费"},
        revoked_account={2022: "", 2023: "", 2024: "设备租赁费", 2025: ""},
    ),
)

# ---------------------------------------------------------------------------
# 客户内部制度口径的逐年演进（applied_rule 随年份取，current_rule 固定到现行版本）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RuleTrack:
    doc: str                    # 制度名称
    # 年度 → (条号, 该年度条文要点)。条号本身也可能随版本调整，故与要点一起按年存。
    by_year: Dict[int, Tuple[str, str]]
    evolution: Dict[int, str]   # 年度 → 从该年到现行版的演变说明


RULE_TRACKS: Dict[str, RuleTrack] = {
    "超预算使用": RuleTrack(
        doc="《预算管理办法》",
        by_year={
            2022: ("第18条", "单项支出超预算10%以内的，可先列支，事后补办审批手续"),
            2023: ("第18条", "单项支出超预算10%以内的，须事前履行审批手续"),
            2024: ("第18条", "取消10%豁免额度，超预算支出须事前审批"),
            2025: ("第18条", "超预算支出须事前审批，单笔超5万元的报总经理办公会审议"),
        },
        evolution={
            2022: "2022版允许10%以内先列支后补审批；2023版改为事前审批；2024版取消10%豁免，"
                  "一律事前审批；2025版对单笔超5万元增加总经理办公会审议环节",
            2023: "2023版要求事前审批；2024版取消10%豁免额度；2025版对单笔超5万元"
                  "增加总经理办公会审议环节",
            2024: "2024版取消10%豁免额度；2025版对单笔超5万元增加总经理办公会审议环节",
            2025: "2025版为现行版本",
        },
    ),
    "无预算支出": RuleTrack(
        doc="《预算管理办法》",
        by_year={
            2022: ("第11条", "无预算不得列支"),
            2023: ("第11条", "无预算不得列支，确需列支的须提交预算调整申请"),
            2024: ("第11条", "无预算列支须经预算委员会追认"),
            2025: ("第11条", "无预算列支须经预算委员会追认，并列入次年预算削减"),
        },
        evolution={
            2022: "2022版绝对禁止；2023版增加预算调整申请程序；2024版改为预算委员会追认；"
                  "2025版增加次年预算削减要求",
            2023: "2023版增加预算调整申请程序；2024版改为预算委员会追认；"
                  "2025版增加次年预算削减要求",
            2024: "2024版改为预算委员会追认；2025版增加次年预算削减要求",
            2025: "2025版为现行版本",
        },
    ),
    "跨科目列支": RuleTrack(
        doc="《费用报销规定》",
        by_year={
            2022: ("第7条", "科目间调剂须经财务负责人签字同意"),
            2023: ("第7条", "科目间调剂须经财务负责人签字同意并附书面说明"),
            2024: ("第9条", "科目调剂须在系统内提交调剂单并留痕"),
            2025: ("第9条", "科目调剂须在系统内提交调剂单并留痕"),
        },
        evolution={
            2022: "2022版仅要求财务负责人签字；2023版增加书面说明；2024版改为系统调剂单留痕，"
                  "条号由第7条调整为第9条；2025版维持系统调剂单留痕",
            2023: "2023版要求签字加书面说明；2024版改为系统调剂单留痕，条号由第7条调整为第9条；"
                  "2025版维持系统调剂单留痕",
            2024: "2024版条号由第7条调整为第9条；2025版维持系统调剂单留痕",
            2025: "2025版为现行版本",
        },
    ),
    "重复报销": RuleTrack(
        doc="《费用报销规定》",
        by_year={
            2022: ("第12条", "同一事项不得重复报销"),
            2023: ("第12条", "同一事项不得重复报销，报销时须登记发票号码"),
            2024: ("第15条", "同一事项不得重复报销，发票号码须录入系统查重"),
            2025: ("第15条", "同一事项不得重复报销，发票查重结果须留存备查"),
        },
        evolution={
            2022: "2022版仅作禁止性规定；2023版增加发票号码登记；2024版上线发票查重，"
                  "条号由第12条调整为第15条；2025版要求查重结果留存备查",
            2023: "2023版增加发票号码登记；2024版上线发票查重，条号由第12条调整为第15条；"
                  "2025版要求查重结果留存备查",
            2024: "2024版条号由第12条调整为第15条；2025版要求查重结果留存备查",
            2025: "2025版为现行版本",
        },
    ),
}

ISSUE_TYPES: Tuple[str, ...] = ("超预算使用", "跨科目列支", "重复报销", "无预算支出")

# 处理状态随年份推移：越早的问题越可能已整改
STATUS_BY_YEAR: Dict[int, Tuple[str, ...]] = {
    2022: ("已整改", "已整改", "整改中"),
    2023: ("已整改", "整改中", "整改中"),
    2024: ("整改中", "整改中", "待整改"),
    2025: ("待整改", "待整改", "整改中"),
}


def rule_text(issue_type: str, year: int) -> Tuple[str, str, str]:
    """返回 (当年适用口径, 现行口径, 口径演变)。"""
    track = RULE_TRACKS[issue_type]
    art_y, text_y = track.by_year[year]
    art_c, text_c = track.by_year[CURRENT_RULE_YEAR]
    applied = f"{year}版{track.doc}{art_y}：{text_y}"
    current = f"{CURRENT_RULE_YEAR}版{track.doc}{art_c}：{text_c}"
    return applied, current, track.evolution[year]


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

@dataclass
class BudgetItem:
    id: str
    entity_name: str
    project_name: str
    owner_dept: str
    budget_account: str
    budget_year: int
    budget_period: str
    amount_yuan: float
    fund_source: str
    approve_date: str
    rule_version: str
    status: str
    remark: str


@dataclass
class Usage:
    id: str
    entity_name: str
    biz_date: str
    period: str
    budget_no: str
    use_dept: str
    expense_account: str
    purpose: str
    amount_yuan: float
    counterparty: str
    handler: str
    approver: str
    doc_type: str
    rule_version: str
    remark: str


@dataclass
class Issue:
    id: str
    period: str
    issue_type: str
    entity_name: str
    voucher_no: str
    budget_no: str
    amount_yuan: float
    description: str
    applied_rule: str
    current_rule: str
    rule_evolution: str
    status: str


@dataclass
class Dataset:
    items: List[BudgetItem] = field(default_factory=list)
    usages: List[Usage] = field(default_factory=list)
    issues: List[Issue] = field(default_factory=list)
    dwd_rows: List[Dict[str, Any]] = field(default_factory=list)

    # -- 可复算校验：每一类问题都必须能从凭证 + 预算条目独立复算出来 --
    def verify(self) -> Dict[str, Any]:
        by_item: Dict[str, List[Usage]] = {}
        for u in self.usages:
            by_item.setdefault(u.budget_no, []).append(u)
        item_by_id = {b.id: b for b in self.items}
        usage_by_id = {u.id: u for u in self.usages}
        errors: List[str] = []

        accounts_by_entity_year: Dict[Tuple[str, int], set] = {}
        for b in self.items:
            accounts_by_entity_year.setdefault(
                (b.entity_name, b.budget_year), set()).add(b.budget_account)

        for it in self.issues:
            u = usage_by_id.get(it.voucher_no)
            if u is None:
                errors.append(f"{it.id}: 凭证不存在 {it.voucher_no}")
                continue
            if abs(u.amount_yuan - it.amount_yuan) > 0.01:
                errors.append(f"{it.id}: 问题金额与凭证金额不一致")
            if u.entity_name != it.entity_name:
                errors.append(f"{it.id}: 主体不一致")
            if it.issue_type == "超预算使用":
                b = item_by_id.get(u.budget_no)
                if not b:
                    errors.append(f"{it.id}: 预算条目不存在")
                    continue
                total = round(sum(x.amount_yuan for x in by_item.get(u.budget_no, [])), 2)
                if total <= b.amount_yuan + 0.01:
                    errors.append(f"{it.id}: 累计列支未超额度，无法复算")
                prior = round(sum(x.amount_yuan for x in by_item[u.budget_no]
                                  if x.biz_date < u.biz_date), 2)
                if prior > b.amount_yuan + 0.01:
                    errors.append(f"{it.id}: 超支并非由该凭证造成")
            elif it.issue_type == "跨科目列支":
                b = item_by_id.get(u.budget_no)
                if not b:
                    errors.append(f"{it.id}: 预算条目不存在")
                    continue
                if u.expense_account == b.budget_account:
                    errors.append(f"{it.id}: 费用科目与预算科目相同，不是跨科目")
                key = (u.entity_name, int(u.period[:4]))
                if u.expense_account not in accounts_by_entity_year.get(key, set()):
                    errors.append(f"{it.id}: 该科目当年无预算，应判为无预算支出")
            elif it.issue_type == "无预算支出":
                key = (u.entity_name, int(u.period[:4]))
                if u.expense_account in accounts_by_entity_year.get(key, set()):
                    errors.append(f"{it.id}: 该科目当年有预算，应判为跨科目列支")
                if u.budget_no:
                    errors.append(f"{it.id}: 无预算支出的凭证不应挂预算编号")
                if it.budget_no:
                    errors.append(f"{it.id}: 无预算支出的问题行不应挂预算编号")
            elif it.issue_type == "重复报销":
                twins = [x for x in self.usages
                         if x.entity_name == u.entity_name
                         and x.counterparty == u.counterparty
                         and abs(x.amount_yuan - u.amount_yuan) < 0.01
                         and x.expense_account == u.expense_account
                         and x.purpose == u.purpose
                         and x.id != u.id]
                if not twins:
                    errors.append(f"{it.id}: 找不到同金额同对手方的另一张凭证")

        # 每类问题都应存在，且凭证金额与问题金额全等
        for it in self.issues:
            if abs(it.amount_yuan - usage_by_id[it.voucher_no].amount_yuan) > 0.01:
                errors.append(f"{it.id}: 金额不等")
        return {
            "ok": not errors,
            "errors": errors,
            "items": len(self.items),
            "usages": len(self.usages),
            "issues": len(self.issues),
            "by_type": {t: sum(1 for i in self.issues if i.issue_type == t)
                        for t in ISSUE_TYPES},
            "by_year": {y: sum(1 for i in self.issues if i.period.startswith(str(y)))
                        for y in YEARS},
            "by_entity": {c.name: sum(1 for i in self.issues if i.entity_name == c.name)
                          for c in COMPANIES},
        }


# ---------------------------------------------------------------------------
# 生成逻辑
# ---------------------------------------------------------------------------

def _rand_amount(rng: random.Random, lo: float, hi: float) -> float:
    return round(rng.uniform(lo, hi), 2)


def _date_in(year: int, month: int, day: int) -> str:
    return date(year, month, day).isoformat()


def build_dataset(seed: int = 20260724) -> Dataset:
    """生成 2 家公司 × 4 年的完整数据集。固定随机种子 → 结果可复现。"""
    rng = random.Random(seed)
    ds = Dataset()
    item_seq = 0
    usage_seq = 0
    issue_seq = 0

    for company in COMPANIES:
        for year in YEARS:
            accounts = company.budget_accounts[year]
            # 预算条目：每家每年 4 条，编号连续
            items: List[BudgetItem] = []
            for idx, acct in enumerate(accounts):
                item_seq += 1
                items.append(BudgetItem(
                    id=f"BUD-{year}-{item_seq:03d}",
                    entity_name=company.name,
                    project_name=f"{year}年度{acct}预算",
                    owner_dept=company.depts[idx % len(company.depts)],
                    budget_account=acct,
                    budget_year=year,
                    budget_period=f"{year}-01~{year}-12",
                    amount_yuan=0.0,       # 稍后按凭证倒推，保证超预算可复算
                    fund_source="自有资金" if idx % 2 == 0 else "上级补助资金",
                    approve_date=_date_in(year, 1, 8 + idx * 3),
                    rule_version=f"{year}版",
                    status="执行中" if year == YEARS[-1] else "已结项",
                    remark="",
                ))

            # 正常凭证：每条预算 2~3 笔
            usages: List[Usage] = []
            for idx, item in enumerate(items):
                for k in range(rng.randint(2, 3)):
                    usage_seq += 1
                    month = rng.randint(2, 11)
                    day = rng.randint(1, 28)
                    usages.append(Usage(
                        id=f"PZ-{year}-{usage_seq:04d}",
                        entity_name=company.name,
                        biz_date=_date_in(year, month, day),
                        period=f"{year}-{month:02d}",
                        budget_no=item.id,
                        use_dept=company.depts[(idx + k) % len(company.depts)],
                        expense_account=item.budget_account,
                        purpose=f"{item.budget_account}日常支出{k + 1}",
                        amount_yuan=_rand_amount(rng, 8000, 42000),
                        counterparty=company.counterparties[
                            rng.randrange(len(company.counterparties))],
                        handler=company.handlers[rng.randrange(len(company.handlers))],
                        approver=company.approvers[rng.randrange(len(company.approvers))],
                        doc_type="费用报销单",
                        rule_version=f"{year}版",
                        remark="",
                    ))

            # 超预算：给第 1 条预算追加一笔大额凭证，使累计列支超过核定额度
            over_item = items[0]
            normal_total = round(sum(u.amount_yuan for u in usages
                                      if u.budget_no == over_item.id), 2)
            quota = round(normal_total * 1.15, 2)
            big = round((quota - normal_total) * 1.4, 2)
            usage_seq += 1
            over_usage = Usage(
                id=f"PZ-{year}-{usage_seq:04d}",
                entity_name=company.name,
                biz_date=_date_in(year, 12, 18),
                period=f"{year}-12",
                budget_no=over_item.id,
                use_dept=over_item.owner_dept,
                expense_account=over_item.budget_account,
                purpose=f"{over_item.budget_account}年度集中结算款",
                amount_yuan=big,
                counterparty=company.counterparties[0],
                handler=company.handlers[0],
                approver=company.approvers[-1],
                doc_type="付款凭证",
                rule_version=f"{year}版",
                remark="",
            )
            usages.append(over_usage)
            over_item.amount_yuan = quota

            # 跨科目列支：费用科目是当年**有**预算的另一科目，但挂在别的预算条目下
            cross_item = items[1]
            cross_account = accounts[2]      # 当年有预算
            usage_seq += 1
            cross_usage = Usage(
                id=f"PZ-{year}-{usage_seq:04d}",
                entity_name=company.name,
                biz_date=_date_in(year, 9, 12),
                period=f"{year}-09",
                budget_no=cross_item.id,
                use_dept=cross_item.owner_dept,
                expense_account=cross_account,
                purpose=f"{cross_account}费用错列{cross_item.budget_account}预算",
                amount_yuan=_rand_amount(rng, 15000, 38000),
                counterparty=company.counterparties[2],
                handler=company.handlers[1],
                approver=company.approvers[0],
                doc_type="费用报销单",
                rule_version=f"{year}版",
                remark="",
            )
            usages.append(cross_usage)

            # 无预算支出：费用科目是当年没有任何预算条目的科目。
            # 该笔支出没有可挂的预算编号（预算编号留空），这正是「无预算」的可判定形态。
            no_budget_account = company.no_budget_account[year]
            usage_seq += 1
            no_budget_usage = Usage(
                id=f"PZ-{year}-{usage_seq:04d}",
                entity_name=company.name,
                biz_date=_date_in(year, 11, 6),
                period=f"{year}-11",
                budget_no="",
                use_dept=company.depts[3],
                expense_account=no_budget_account,
                purpose=f"{no_budget_account}未列入当年预算的支出",
                amount_yuan=_rand_amount(rng, 12000, 32000),
                counterparty=company.counterparties[1],
                handler=company.handlers[2],
                approver=company.approvers[0],
                doc_type="费用报销单",
                rule_version=f"{year}版",
                remark="",
            )
            usages.append(no_budget_usage)

            # 重复报销：同金额、同对手方、同科目、同事由，两张不同凭证
            dup_item = items[2]
            dup_amount = _rand_amount(rng, 9000, 21000)
            dup_purpose = f"{dup_item.budget_account}年度咨询服务报销"
            dup_counterparty = company.counterparties[3]
            for k, day in enumerate((16, 21)):
                usage_seq += 1
                usages.append(Usage(
                    id=f"PZ-{year}-{usage_seq:04d}",
                    entity_name=company.name,
                    biz_date=_date_in(year, 7, day),
                    period=f"{year}-07",
                    budget_no=dup_item.id,
                    use_dept=dup_item.owner_dept,
                    expense_account=dup_item.budget_account,
                    purpose=dup_purpose,
                    amount_yuan=dup_amount,
                    counterparty=dup_counterparty,
                    handler=company.handlers[0],
                    approver=company.approvers[0],
                    doc_type="费用报销单",
                    rule_version=f"{year}版",
                    remark="" if k == 0 else "与同月另一张凭证金额、事项一致",
                ))

            # 其余预算条目的核定额度：按该条目下**全部**凭证合计的 1.2 倍倒推，
            # 保证「只有第 1 条预算真的超支」这一事实成立（其余条目均可复算为未超）
            for item in items[1:]:
                s = round(sum(u.amount_yuan for u in usages
                              if u.budget_no == item.id), 2)
                item.amount_yuan = round(s * 1.2, 2)

            ds.items.extend(items)
            ds.usages.extend(usages)

            # ---- 问题流水：由上面构造出的凭证推出 ----
            issues: List[Issue] = []

            def add_issue(itype: str, usage: Usage, budget_no: str,
                          desc: str) -> None:
                nonlocal issue_seq
                issue_seq += 1
                applied, current, evolution = rule_text(itype, year)
                statuses = STATUS_BY_YEAR[year]
                issues.append(Issue(
                    id=f"WT-{year}-{issue_seq:03d}",
                    period=usage.period,
                    issue_type=itype,
                    entity_name=usage.entity_name,
                    voucher_no=usage.id,
                    budget_no=budget_no,
                    amount_yuan=usage.amount_yuan,
                    description=desc,
                    applied_rule=applied,
                    current_rule=current,
                    rule_evolution=evolution,
                    status=statuses[(issue_seq - 1) % len(statuses)],
                ))

            total_over = round(sum(u.amount_yuan for u in usages
                                    if u.budget_no == over_item.id), 2)
            add_issue(
                "超预算使用", over_usage, over_item.id,
                f"{over_item.budget_account}预算核定额度 {over_item.amount_yuan:,.2f} 元，"
                f"本年累计列支 {total_over:,.2f} 元，超出额度 "
                f"{total_over - over_item.amount_yuan:,.2f} 元；凭证 "
                f"{over_usage.id} 为造成超支的临界凭证",
            )
            add_issue(
                "跨科目列支", cross_usage, cross_item.id,
                f"凭证 {cross_usage.id} 费用科目为{cross_account}，"
                f"却挂在{cross_item.budget_account}预算条目 {cross_item.id} 下，"
                f"未见科目调剂审批手续（{cross_account}当年另有预算条目）",
            )
            add_issue(
                "重复报销", usages[-1], dup_item.id,
                f"凭证 {usages[-1].id} 与同月凭证 {usages[-2].id} 的对手方、金额、"
                f"费用科目与报销事由完全一致，金额均为 {dup_amount:,.2f} 元，"
                f"疑重复报销",
            )
            add_issue(
                "无预算支出", no_budget_usage, "",
                f"凭证 {no_budget_usage.id} 列支科目{no_budget_account}，"
                f"该主体 {year} 年度未下达该科目预算，凭证亦未挂预算编号，"
                f"属无预算支出",
            )
            ds.issues.extend(issues)

            # ---- dwd_transaction：同两家主体的通用凭证明细 ----
            for u in usages:
                ds.dwd_rows.append({
                    "公司": company.name,
                    "统一社会信用代码": company.code,
                    "期间": u.period,
                    "业务日期": u.biz_date,
                    "科目": u.expense_account,
                    "金额": f"{u.amount_yuan:.2f}",
                    "业务类型": "报销",
                    "凭证号": u.id,
                    "对方单位": u.counterparty,
                    "预算编号": u.budget_no,
                })

    return ds


# ---------------------------------------------------------------------------
# 最小 xlsx 写入器（纯标准库）
# ---------------------------------------------------------------------------

def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _col_name(idx: int) -> str:
    name = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        name = chr(65 + rem) + name
    return name


def _cell_xml(ref: str, value: Any) -> str:
    if isinstance(value, bool):
        value = str(value)
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"><v>{value}</v></c>'
    text = _xml_escape(str(value))
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


def _sheet_xml(rows: Sequence[Sequence[Any]]) -> str:
    parts = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
             "<sheetData>"]
    for r, row in enumerate(rows, 1):
        cells = []
        for c, val in enumerate(row):
            if val is None or val == "":
                continue
            cells.append(_cell_xml(f"{_col_name(c)}{r}", val))
        if cells:
            parts.append(f'<row r="{r}">{"".join(cells)}</row>')
    parts.append("</sheetData></worksheet>")
    return "".join(parts)


def write_xlsx(path: str | Path, sheets: Sequence[Tuple[str, Sequence[Sequence[Any]]]]) -> None:
    """写一个最小但可被 Excel / openpyxl / 本项目读取器打开的 xlsx。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = len(sheets)
    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    for i in range(1, n + 1):
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            f'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
    content_types.append("</Types>")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>")

    sheet_tags = "".join(
        f'<sheet name="{_xml_escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(sheets, 1))
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheet_tags}</sheets></workbook>")

    wb_rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for i in range(1, n + 1):
        wb_rels.append(f'<Relationship Id="rId{i}" '
                       f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                       f'Target="worksheets/sheet{i}.xml"/>')
    wb_rels.append(f'<Relationship Id="rId{n + 1}" '
                   f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
                   f'Target="styles.xml"/>')
    wb_rels.append("</Relationships>")

    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
        '<cellXfs count="1"><xf xfId="0"/></cellXfs>'
        "</styleSheet>")

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "".join(content_types))
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", "".join(wb_rels))
        z.writestr("xl/styles.xml", styles)
        for i, (_, rows) in enumerate(sheets, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(rows))


def _serial(datestr: str) -> int:
    y, m, d = (int(x) for x in datestr.split("-"))
    return (date(y, m, d) - EXCEL_EPOCH).days


# ---------------------------------------------------------------------------
# 导出为三张 Excel
# ---------------------------------------------------------------------------

ITEM_HEADER = ["序号", "预算编号", "预算归属单位", "预算项目名称", "归口部门", "预算科目",
                "预算年度", "预算期间", "预算金额（元）", "资金来源", "下达日期",
                "适用口径版本", "状态", "备注"]
USAGE_HEADER = ["序号", "凭证号", "记账日期", "会计期间", "预算编号", "使用单位", "使用部门",
                "费用科目", "摘要/用途", "金额（元）", "交易对手", "经办人", "审批人",
                "单据类型", "适用口径版本", "备注"]
ISSUE_HEADER = ["序号", "问题编号", "检查期间", "问题类型", "涉及单位", "涉及凭证号",
                "预算编号", "问题金额（元）", "问题描述", "当年适用口径", "现行口径",
                "口径演变", "处理状态"]

ITEM_NOTE = ("列说明：预算编号为预算条目主键；预算归属单位为预算下达主体；"
             "预算金额为核定额度；下达日期按 Excel 日期序列号存储。")
USAGE_NOTE = ("列说明：凭证号为凭证明细主键；预算编号关联预算条目表；"
              "金额为该笔凭证实际列支金额；记账日期按 Excel 日期序列号存储。")
ISSUE_NOTE = ("每个 sheet 为一类问题；问题金额等于所涉凭证金额；"
              "当年适用口径按问题发生年度取值，现行口径统一到 2025 版。")


def export_xlsx(ds: Dataset, out_dir: str | Path) -> Dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    # 约定：第 1 行为填写说明，第 2 行为表头，第 3 行起为数据
    item_rows: List[List[Any]] = [["预算条目表填写说明"], ITEM_HEADER]
    for i, b in enumerate(ds.items, 1):
        item_rows.append([i, b.id, b.entity_name, b.project_name, b.owner_dept,
                          b.budget_account, b.budget_year, b.budget_period,
                          b.amount_yuan, b.fund_source, _serial(b.approve_date),
                          b.rule_version, b.status, b.remark])
    write_xlsx(out / "预算条目.xlsx", [("预算条目", item_rows)])

    usage_rows: List[List[Any]] = [["预算使用明细表填写说明"], USAGE_HEADER]
    for i, u in enumerate(ds.usages, 1):
        usage_rows.append([i, u.id, _serial(u.biz_date), u.period, u.budget_no,
                           u.entity_name, u.use_dept, u.expense_account, u.purpose,
                           u.amount_yuan, u.counterparty, u.handler, u.approver,
                           u.doc_type, u.rule_version, u.remark])
    write_xlsx(out / "预算使用明细.xlsx", [("预算使用明细", usage_rows)])

    issue_sheets: List[Tuple[str, List[List[Any]]]] = []
    for itype in ISSUE_TYPES:
        rows: List[List[Any]] = [[f"{itype}问题填写说明"], ISSUE_HEADER]
        seq = 1
        for it in ds.issues:
            if it.issue_type != itype:
                continue
            rows.append([seq, it.id, it.period, it.issue_type, it.entity_name,
                         it.voucher_no, it.budget_no, it.amount_yuan, it.description,
                         it.applied_rule, it.current_rule, it.rule_evolution, it.status])
            seq += 1
        issue_sheets.append((itype, rows))
    write_xlsx(out / "问题流水.xlsx", issue_sheets)

    return {p.name: str(p) for p in out.glob("*.xlsx")}


def main() -> int:
    ap = argparse.ArgumentParser(description="生成虚构测试数据（2 家公司 × 4 年）")
    ap.add_argument("--out", default="测试数据", help="输出目录")
    ap.add_argument("--seed", type=int, default=20260724)
    ap.add_argument("--print-summary", action="store_true")
    args = ap.parse_args()

    ds = build_dataset(seed=args.seed)
    report = ds.verify()
    if not report["ok"]:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise SystemExit("数据自检未通过：问题无法从凭证复算")
    files = export_xlsx(ds, args.out)
    if args.print_summary:
        print(json.dumps({"summary": report, "files": files},
                         ensure_ascii=False, indent=2))
    else:
        print(f"已生成：{args.out}（预算条目 {report['items']}、"
              f"凭证 {report['usages']}、问题 {report['issues']}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
