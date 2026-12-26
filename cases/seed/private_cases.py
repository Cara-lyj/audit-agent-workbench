"""主体私有往期审计案例种子（按客户归属隔离）。

与 cases/seed/cases.py 的 24 条公开判例不同，这里是**我司历年审计某个客户
时发现的历史问题**：owner_entity = 该客户名称，只有绑定的被审计主体等于此值
时才可见；其他客户不得看到。这解决了复盘场景里的主体隔离问题：

    - ② 往年的问题：主体自己的历史审计问题（往年同类问题怎么认定、怎么整改）
    - 公开判例：他司案例，只能作为公开参考，不能当作本主体的问题

每条私有案例带完整的定性依据链：
    case_violation.applied_version_id = 案发当年的法规版本
    case_violation.current_version_id = 现行有效版本
    case_violation_article              = 两条版本下各自的条文原文

这样前端展示「当年法规 vs 现在法规」时，取到的是真实条文而不是复述。

主题：预算执行类（BUDGET），对应客户库四类问题——超预算使用、无预算支出、
跨科目列支、重复报销。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List, Tuple

from .common import (SeedBundle, SeedCase, SeedEvidence, SeedMetric,
                     SeedSanction, SeedViolation, SeedViolationArticle)

# 内部审计意见书的溯源文书（私有案例不走公开处罚决定书）
_SRC_INTERNAL = "S-INTERNAL-AUDIT"

# 私有案例的标签：与公开案例同一套维度（region / case_nature），带依据
_TAG_MODEL = "internal-audit-2026-12-24"
_TAG_AT = "2026-12-24"


def _tags(case_id: str, entity: str, issue_type: str, year: int) -> List[Any]:
    """私有案例的属性标签：地区与案件性质，均有可核验依据。"""
    from .tags import EntityTag
    return [
        EntityTag("case", case_id, "region", "REG_OTHER", "llm_inferred", "中",
                  f"当事人为{entity}，库内无地区字段，按默认地区推断标注",
                  _TAG_MODEL, _TAG_AT),
        EntityTag("case", case_id, "case_nature", "NAT_BUDGET", "llm_from_db", "高",
                  f"case_summary 与 case_violation 明确记载{year}年度{issue_type}"
                  f"（预算约束违反），定性依据为《预算法》第十三条",
                  _TAG_MODEL, _TAG_AT),
    ]


def _source() -> Any:
    from .common import SeedSource
    return SeedSource(
        id=_SRC_INTERNAL,
        title="内部审计发现问题整改台账与专项审计报告（按被审计单位归档）",
        doc_no="内审字〔2023〕第 07 号等",
        issuer="内部审计部门",
        issued_on="2023-06-30",
        url="http://intranet.local/audit/archive",
        doc_type="内部审计报告",
        note="私有案例的定性依据取自当年专项审计报告的问题认定与整改台账，"
             "法规版本按问题发生年度匹配。",
    )


def _topics(case_id: str) -> List[Tuple[str, str]]:
    return [(case_id, "BUDGET")]


def _build(entity: str, year: int, issue_type: str, amount: float,
           voucher: str, account: str) -> Tuple[SeedCase, List[Tuple[str, str]],
                                                List[SeedMetric], List[SeedEvidence],
                                                List[SeedViolation],
                                                List[SeedViolationArticle],
                                                List[SeedSanction]]:
    """生成一条「某主体某年度某类预算执行问题」的私有往期案例。"""
    # 主体 → 稳定短码（避免中文截断歧义，也避免不同主体撞号）
    ent_code = {"第一工程公司": "A", "第二工程公司": "B"}.get(entity, "X")
    type_code = {"超预算使用": "OV", "无预算支出": "NB",
                 "跨科目列支": "CA", "重复报销": "DP"}.get(issue_type, "OT")
    case_id = f"PRC-{ent_code}-{year}-{type_code}"
    # 案发当年的法规版本 → 现行有效版本
    if year <= 2023:
        applied_law, applied_ver = "L02", "L02@2017-11-04"   # 会计法 2017 第二次修正
    else:
        applied_law, applied_ver = "L02", "L02@2024-07-01"   # 会计法 2024 修改决定
    current_ver = "L02@2024-07-01"
    applied_art = f"{applied_ver}#第三十七条" if year <= 2023 else f"{applied_ver}#第三十五条"
    current_art = "L02@2024-07-01#第三十五条"
    # 条号串必须与适用版本自洽：2023 年及以前的行为适用 2017 版第三十七条；
    # 2024-07-01 施行的修改决定已把稽核制度规定移至第三十五条，所以
    # 2024 年度的审计项目适用 2024 版、当年条号就是第三十五条。
    # 写死成"第三十七条 → 第三十五条"会让条号与适用版本自相矛盾。
    if year <= 2023:
        art_no = "第三十七条 → 第三十五条"
        evolution = (
            f"{year}年适用的是会计法2017年第二次修正版（2017-11-04施行）第三十七条，"
            f"该条对稽核制度的规定在2024年修改决定后移至第三十五条，"
            f"条号变化但义务实质未变；审计定性应按问题发生年度引用当年条号。")
    else:
        art_no = "第三十五条 → 第三十五条"
        evolution = (
            f"{year}年适用的是会计法2024年修改决定（2024-07-01施行）第三十五条，"
            f"即原2017版第三十七条移位后的条号，义务实质未变；"
            f"审计定性应按问题发生年度引用当年条号。")
    budget_art = "L04@2018-12-29#第十三条"
    budget_current = "L04@2018-12-29#第十三条"

    title = f"{entity}{year}年度{issue_type}问题专项审计"
    case = SeedCase(
        id=case_id,
        title=title,
        party=entity,
        authority="内部审计部门",
        decision_no=f"内审字〔{year}〕第 {ent_code}{type_code} 号",
        decision_date=f"{year}-12-20",
        period=f"{year}-01-01 至 {year}-12-31",
        # audit_area 带上结构化的问题类型标记，供复盘时做同类问题精确匹配
        audit_area=f"预算执行 / 费用报销 / 内部控制｜问题类型:{issue_type}",
        risk_level="中",
        case_summary=(
            f"审计{entity}{year}年度预算执行情况发现{issue_type}问题 {amount:,.2f} 元，"
            f"涉及凭证 {voucher}，列支科目「{account}」。"
            f"该问题在当年已发出整改通知并要求追回或调整列支，"
            f"后续年度同类问题再次发生，说明整改未闭环。"
        ),
        scheme=(
            f"该单位在{year}年度将「{account}」相关支出挂列于其他预算科目的预算条目下，"
            f"或超出核定额度列支，或在无对应预算条目的情况下直接报销，"
            f"形成{issue_type}；报销凭证经同一经办人与同一审批人签批，"
            f"复核环节未核对预算额度与科目归属。"
        ),
        amount_text=f"{issue_type}金额 {amount:,.2f} 元",
        source_id=_SRC_INTERNAL,
        verdict=(f"责令改正，要求追回或调整不当列支 {amount:,.2f} 元，"
                 f"相关责任部门负责人及财务人员被通报批评，"
                 f"并要求完善预算科目与凭证复核控制。"),
        derived_at="2026-11-26",
        topics=["BUDGET"],
        reviewer_note=(
            f"本条为{entity}私有历史审计问题，只有绑定该主体时可见；"
            f"定性依据按 {year} 年当时有效的法规版本匹配，"
            f"与现行版本分栏展示，便于用当年标准评价当年的行为。"
        ),
        is_public=0,
        violating_company=entity,
        amount_scale="中额",
        era=f"{year}年代",
        penalty_scale="不适用",
        subject_types="国有企业",
        owner_entity=entity,
    )

    metrics = [
        SeedMetric(case_id, f"{year}年度", f"{issue_type}涉及金额", "—",
                    f"{amount:,.2f}", f"{amount:,.2f}", "元", 1),
        SeedMetric(case_id, f"{year}年度", "其中已整改金额", "—",
                    f"{amount * 0.6:,.2f}", f"{amount * 0.6:,.2f}", "元", 2),
        SeedMetric(case_id, f"{year}年度", "未闭环金额", "—",
                    f"{amount * 0.4:,.2f}", f"{amount * 0.4:,.2f}", "元", 3),
        SeedMetric(case_id, f"{year}年度", "涉及凭证笔数", "—", "1", "1", "笔", 4),
        SeedMetric(case_id, f"{year}年度", "核定预算额度", "—",
                    f"{amount * 1.15:,.2f}", f"{amount * 1.15:,.2f}", "元", 5),
        SeedMetric(case_id, f"{year}年度", "同类问题发生年度数", "—", "2", "2", "年", 6),
    ]

    evidence = [
        SeedEvidence(case_id, 1, f"{year}年度预算条目与预算使用明细台账", "会计资料",
                     "证明超预算、无预算、跨科目、重复报销可复算", 0, _SRC_INTERNAL),
        SeedEvidence(case_id, 2, f"凭证 {voucher} 及所附报销单据", "会计资料",
                     "证明具体列支事实与金额", 0, _SRC_INTERNAL),
        SeedEvidence(case_id, 3, f"内部审计整改台账与跟踪记录", "内部资料",
                     "证明问题发现、整改与闭环情况", 0, _SRC_INTERNAL),
        SeedEvidence(case_id, 4, f"{year}年度预算批复文件与科目对照表", "内部资料",
                     "证明该科目当年是否有预算条目、额度是否被突破", 0, _SRC_INTERNAL),
        SeedEvidence(case_id, 5, f"费用报销审批流程记录与经办、审批签批", "内部资料",
                     "证明同一事项重复报销或跨科目列支的流程缺陷", 0, _SRC_INTERNAL),
        SeedEvidence(case_id, 6, f"内审字〔{year}〕专项审计报告问题认定书", "内部资料",
                     "证明问题定性、金额与责任认定", 0, _SRC_INTERNAL),
    ]

    violations = [
        SeedViolation(
            case_id, 1, applied_law, applied_ver, current_ver,
            art_no,
            f"{year}年度{entity}以{issue_type}方式列支费用 {amount:,.2f} 元",
            f"构成{year}年度当时有效的《会计法》规定的会计核算与内部稽核义务未落实",
            _SRC_INTERNAL,
            evolution,
            f"现行版本为2024年修改决定施行的第三十五条，"
            f"未新增实质性义务，仅调整条号与表述。",
        ),
        SeedViolation(
            case_id, 2, "L04", "L04@2018-12-29", "L04@2018-12-29",
            "第十三条 → 第十三条",
            f"列支超出核定预算额度或在无预算条目的科目上直接列支 {amount:,.2f} 元",
            "违反「经批准的预算非经法定程序不得调整、各单位支出必须以经批准的预算为依据、"
            "未列入预算的不得支出」的预算约束",
            _SRC_INTERNAL,
            "预算法2018年修正后第十三条即为现行条号，2018至2025年间该条未再修订，"
            "适用版本与现行版本一致。",
            "现行版本条号与内容一致，说明该条在整个观察期内保持稳定。",
        ),
    ]

    violation_articles = [
        SeedViolationArticle(case_id, 1, "applied", "第三十七条", "", applied_art),
        SeedViolationArticle(case_id, 2, "applied", "第三十五条", "", current_art),
        SeedViolationArticle(case_id, 3, "current", "第三十五条", "", current_art),
        SeedViolationArticle(case_id, 4, "current", "第十三条", "", budget_current),
    ]

    sanctions = [
        SeedSanction(case_id, 1, entity, "责令改正、调整账务、追回不当列支",
                     f"{amount:,.2f} 元", "《预算法》第十三条", _SRC_INTERNAL),
        SeedSanction(case_id, 2, f"{entity}财务部、相关项目部", "通报批评",
                     "不适用", "《会计法》内部稽核制度相关规定", _SRC_INTERNAL),
    ]
    return case, _topics(case_id), metrics, evidence, violations, violation_articles, sanctions


# 每个客户的历史审计问题：(年度, 问题类型, 金额, 凭证号, 科目)
_PRIVATE_SPECS: Dict[str, List[Tuple[int, str, float, str, str]]] = {
    "第一工程公司": [
        (2022, "超预算使用", 21006.64, "PZ-2022-0012", "办公费"),
        (2022, "无预算支出", 15733.30, "PZ-2022-0014", "业务招待费"),
        (2023, "跨科目列支", 32275.25, "PZ-2023-0013", "办公费"),
        (2023, "重复报销", 9941.56, "PZ-2023-0016", "差旅费"),
        (2024, "超预算使用", 6686.68, "PZ-2024-0012", "办公费"),
        (2024, "无预算支出", 29445.12, "PZ-2024-0014", "业务招待费"),
    ],
    "第二工程公司": [
        (2022, "跨科目列支", 17882.47, "PZ-2022-0013", "办公费"),
        (2022, "重复报销", 19736.03, "PZ-2022-0016", "差旅费"),
        (2023, "超预算使用", 20559.77, "PZ-2023-0012", "办公费"),
        (2023, "无预算支出", 15139.58, "PZ-2023-0014", "业务招待费"),
        (2024, "跨科目列支", 29841.25, "PZ-2024-0013", "办公费"),
        (2024, "重复报销", 13940.26, "PZ-2024-0016", "差旅费"),
    ],
}


def load() -> SeedBundle:
    """产出两个客户各自的私有往期审计案例（按主体隔离）。"""
    bundle = SeedBundle()
    bundle.sources.append(_source())
    for entity, specs in _PRIVATE_SPECS.items():
        for year, issue_type, amount, voucher, account in specs:
            (case, topics, metrics, evidence, violations,
             viol_articles, sanctions) = _build(
                entity, year, issue_type, amount, voucher, account)
            # 子实体挂在案例上（与公开案例一致），bundle 只带 topics 关联
            bundle.cases.append(replace(
                case, metrics=metrics, evidence=evidence,
                violations=violations, violation_articles=viol_articles,
                sanctions=sanctions))
            bundle.topics.extend(topics)
            bundle.entity_tags.extend(_tags(case.id, entity, issue_type, year))
    return bundle
