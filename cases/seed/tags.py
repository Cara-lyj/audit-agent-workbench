"""属性标签种子数据：词表 + 案例标注 + 法规版本标注。

只用两张表：tag_value（词表，维度并成普通列）与 entity_tag（标注，案例/法规共用）。
每条标注保留 source/confidence/basis，区分「依据库内字段」与「模型推断」。
标注固化为种子，重跑 build_db.py 完全复现，不依赖外部大模型 API。

只保留两个需要语义判断的维度（案件性质 case_nature / 地区 region）。
金额规模、年代、处罚规模、主体类型四个规则维度已迁移为 case_record 普通字段
（amount_scale / era / penalty_scale / subject_types），不再走标签体系。

案例标注：2026-11-27 逐案阅读 case_record/case_metric/case_sanction/case_violation 完成。
法规版本标注：2026-12-03 按 law_version 的版本标签、状态与案例引用关系完成，
重点覆盖 12 个已废止的往期版本，让案例与当年适用版本靠同一套标签值连通。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from .common import SeedBundle

MODEL = "hunyuan-session-2026-11-27"
ANNOTATED_AT = "2026-11-27"
LAW_MODEL = "rule-from-version-meta-2026-12-03"
LAW_ANNOTATED_AT = "2026-12-03"


@dataclass(frozen=True)
class TagValue:
    id: str
    dimension: str
    dimension_name: str
    dimension_definition: str
    value: str
    definition: str
    multi_value: int
    source_kind: str
    sort_no: int


@dataclass(frozen=True)
class EntityTag:
    target_type: str
    target_id: str
    dimension: str
    value_id: str
    source: str
    confidence: str
    basis: str
    model: str
    annotated_at: str


# 维度元数据：改词表只改这里，字典表从取值行上冗余存储，不再单独建维度表。
# 只保留两个需要语义判断的维度；金额规模/年代/处罚规模/主体类型已迁移为
# case_record 普通字段（amount_scale/era/penalty_scale/subject_types），不再走标签体系。
_DIMS = {
    "region": ("当事人所在地区", "主要被处罚当事人所在地；库内无字段，由模型依据名称或公开注册信息标注", 0, "inferred"),
    "case_nature": ("案件性质", "依据 case_summary / scheme / case_violation 认定的违法性质，可多值", 1, "from_db"),
}


def _v(value_id: str, dim: str, value: str, definition: str, sort_no: int) -> TagValue:
    name, dim_definition, multi, kind = _DIMS[dim]
    return TagValue(value_id, dim, name, dim_definition, value, definition,
                    multi, kind, sort_no)


VALUES: Tuple[TagValue, ...] = (
    # 地区
    _v("REG_GD", "region", "广东", "广东", 1),
    _v("REG_NX", "region", "宁夏", "宁夏", 2),
    _v("REG_BJ", "region", "北京", "北京", 3),
    _v("REG_OTHER", "region", "其他", "上述以外地区", 4),
    # 案件性质（案例与法规版本共用同一套值）
    _v("NAT_FRAUD", "case_nature", "财务造假", "虚增收入、利润、货币资金等", 1),
    _v("NAT_OCCUPY", "case_nature", "资金占用", "关联方非经营性资金占用", 2),
    _v("NAT_DISCLOSE", "case_nature", "信息披露违规", "虚假记载、重大遗漏、虚假陈述", 3),
    _v("NAT_AUDIT", "case_nature", "审计未勤勉尽责", "审计程序缺陷、证据不充分", 4),
    _v("NAT_ACCOUNT", "case_nature", "会计资料虚假", "会计资料不真实", 5),
    _v("NAT_BUDGET", "case_nature", "预算执行违规",
       "超预算列支、无预算支出、跨科目列支、重复报销等预算约束违反", 6),
)


def _tag(case_id: str, dimension: str, value_id: str, source: str,
         confidence: str, basis: str) -> EntityTag:
    return EntityTag("case", case_id, dimension, value_id, source, confidence,
                     basis, MODEL, ANNOTATED_AT)


# 全部 24 案的属性标注统一在本文件维护，避免标签数据与案例数据分离。
ANNOTATIONS: Tuple[CaseTag, ...] = (
    # ---------------- RCA01 康美药业 ----------------
    _tag("RCA01", "region", "REG_GD", "llm_inferred", "中",
         "当事人康美药业股份有限公司为广东企业；库内无地区字段，由模型依据公开注册信息标注，需人工复核"),
    _tag("RCA01", "case_nature", "NAT_FRAUD", "llm_from_db", "高",
         "case_summary「系统性虚增营业收入、利息收入、营业利润、货币资金、固定资产、在建工程和投资性房地产」"),
    _tag("RCA01", "case_nature", "NAT_OCCUPY", "llm_from_db", "高",
         "scheme「未经审批向控股股东及关联方提供非经营性资金…」；amount_text「累计非经营性资金占用116.19亿元」"),
    _tag("RCA01", "case_nature", "NAT_DISCLOSE", "llm_from_db", "高",
         "case_violation「披露的定期报告存在虚假记载和重大遗漏」"),

    # ---------------- RCA02 银广夏 ----------------
    _tag("RCA02", "region", "REG_NX", "llm_inferred", "高",
         "party「广夏（银川）实业股份有限公司」名称含银川（宁夏）；库内无地区字段，名称可验证"),
    _tag("RCA02", "case_nature", "NAT_FRAUD", "llm_from_db", "高",
         "case_summary「累计虚构销售收入104,962.60万元…导致虚增利润77,156.70万元」"),
    _tag("RCA02", "case_nature", "NAT_ACCOUNT", "llm_from_db", "高",
         "case_violation「1998年度会计资料虚假」「1999年后会计资料虚假」"),
    _tag("RCA02", "case_nature", "NAT_DISCLOSE", "llm_from_db", "高",
         "case_violation「构成《证券法》第一百七十七条规定的虚假陈述行为」"),

    # ---------------- RCA03 正中珠江 ----------------
    _tag("RCA03", "region", "REG_GD", "llm_inferred", "高",
         "party「广东正中珠江会计师事务所（特殊普通合伙）」名称含广东；库内无地区字段，名称可验证"),
    _tag("RCA03", "case_nature", "NAT_AUDIT", "llm_from_db", "高",
         "case_summary「未按审计准则执行恰当程序、未获取充分适当审计证据…未勤勉尽责」"),
    _tag("RCA03", "case_nature", "NAT_DISCLOSE", "llm_from_db", "高",
         "case_summary「出具的审计报告存在虚假记载」"),

    # ---------------- RCA04 中兴财光华 ----------------
    _tag("RCA04", "region", "REG_BJ", "llm_inferred", "中",
         "当事人中兴财光华会计师事务所为北京机构；库内无地区字段，由模型依据公开信息标注，需人工复核"),
    _tag("RCA04", "case_nature", "NAT_AUDIT", "llm_from_db", "高",
         "case_summary「中兴财光华出具标准无保留意见，证监会认定其未勤勉尽责」"),
    _tag("RCA04", "case_nature", "NAT_FRAUD", "llm_from_db", "高",
         "case_summary「斯太尔将预收的2亿元政府奖励资金包装成…技术许可收入，2016年虚增营业收入18,867.92万元」"),

    # ---- RCA05 康得新 ----
    _tag('RCA05', 'region', 'REG_OTHER', 'llm_inferred', '中', '当事人为江苏企业，库内无地区字段，推断标注需人工复核'),
    _tag('RCA05', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「四年累计虚增利润约115.3亿元」'),
    _tag('RCA05', 'case_nature', 'NAT_OCCUPY', 'llm_from_db', '高', 'summary「资金被全额归集至康得集团」'),
    _tag('RCA05', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「定期报告虚假记载、未披露重大担保」'),
    # ---- RCA06 瑞幸咖啡 ----
    _tag('RCA06', 'region', 'REG_BJ', 'llm_inferred', '中', '当事人含瑞幸咖啡（北京）有限公司，库内无地区字段，推断标注需人工复核'),
    _tag('RCA06', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚构商品券业务…虚增收入、成本、利润」'),
    _tag('RCA06', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「境内关联方信息披露违法」'),
    _tag('RCA06', 'case_nature', 'NAT_ACCOUNT', 'llm_from_db', '高', 'violation「会计资料不真实」'),
    # ---- RCA07 乐视网 ----
    _tag('RCA07', 'region', 'REG_BJ', 'llm_inferred', '高', 'party 名称含「北京」；库内无地区字段，名称可验证'),
    _tag('RCA07', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「十年财务造假」「虚假资金循环」'),
    _tag('RCA07', 'case_nature', 'NAT_OCCUPY', 'llm_from_db', '中', 'summary「未披露关联交易」'),
    _tag('RCA07', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「虚假记载、未披露关联交易与担保」'),
    # ---- RCA08 獐子岛 ----
    _tag('RCA08', 'region', 'REG_OTHER', 'llm_inferred', '中', '当事人为辽宁企业，库内无地区字段，推断标注需人工复核'),
    _tag('RCA08', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚减成本虚增利润」「虚减利润」'),
    _tag('RCA08', 'case_nature', 'NAT_ACCOUNT', 'llm_from_db', '高', 'summary「存货盘点数据不可靠」'),
    _tag('RCA08', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「公告虚假记载」'),
    # ---- RCA09 尔康制药 ----
    _tag('RCA09', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「湖南」；库内无地区字段，名称可验证'),
    _tag('RCA09', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚增收入与净利润」'),
    _tag('RCA09', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「定期报告虚假记载」'),
    # ---- RCA10 雅百特 ----
    _tag('RCA10', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「江苏」；库内无地区字段，名称可验证'),
    _tag('RCA10', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚构海外工程…虚增收入利润」'),
    _tag('RCA10', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「定期报告虚假记载」'),
    # ---- RCA11 大智慧 ----
    _tag('RCA11', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「上海」；库内无地区字段，名称可验证'),
    _tag('RCA11', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚增收入」「虚增利润」'),
    _tag('RCA11', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「定期报告虚增利润」'),
    _tag('RCA11', 'case_nature', 'NAT_AUDIT', 'llm_from_db', '中', 'case_sanction 立信所被罚没，审计机构未勤勉尽责'),
    # ---- RCA12 万家文化 ----
    _tag('RCA12', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「浙江」；库内无地区字段，名称可验证'),
    _tag('RCA12', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「误导性陈述与重大遗漏」'),
    # ---- RCA13 绿大地 ----
    _tag('RCA13', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「云南」；库内无地区字段，名称可验证'),
    _tag('RCA13', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚增资产、虚增业务收入」'),
    _tag('RCA13', 'case_nature', 'NAT_ACCOUNT', 'llm_from_db', '中', 'summary「伪造合同及银行单据」'),
    _tag('RCA13', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「虚假记载」'),
    # ---- RCA14 万福生科 ----
    _tag('RCA14', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「湖南」；库内无地区字段，名称可验证'),
    _tag('RCA14', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚增销售收入与营业利润」'),
    _tag('RCA14', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「虚假记载、未披露停产事项」'),
    # ---- RCA15 新中基 ----
    _tag('RCA15', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「新疆」；库内无地区字段，名称可验证'),
    _tag('RCA15', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「连续六年虚构番茄酱购销」'),
    _tag('RCA15', 'case_nature', 'NAT_OCCUPY', 'llm_from_db', '高', 'summary「隐瞒关联关系」'),
    _tag('RCA15', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「虚假记载、隐瞒关联方交易」'),
    # ---- RCA16 风华高科 ----
    _tag('RCA16', 'region', 'REG_GD', 'llm_inferred', '高', 'party 名称含「广东」；库内无地区字段，名称可验证'),
    _tag('RCA16', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「假转让…虚增利润」'),
    _tag('RCA16', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「定期报告虚假记载」'),
    # ---- RCA17 紫晶存储 ----
    _tag('RCA17', 'region', 'REG_GD', 'llm_inferred', '高', 'party 名称含「广东」；库内无地区字段，名称可验证'),
    _tag('RCA17', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚构销售合同…虚增营收利润」'),
    _tag('RCA17', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「欺诈发行与信息披露违法」'),
    # ---- RCA18 泽达易盛 ----
    _tag('RCA18', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「天津」；库内无地区字段，名称可验证'),
    _tag('RCA18', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚增收入利润」「虚增在建工程」'),
    _tag('RCA18', 'case_nature', 'NAT_OCCUPY', 'llm_from_db', '中', 'summary「未披露关联交易及股权代持」'),
    _tag('RCA18', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「欺诈发行及信披违法」'),
    # ---- RCA19 金通灵 ----
    _tag('RCA19', 'region', 'REG_OTHER', 'llm_inferred', '高', 'party 名称含「江苏」相关登记机关；库内无地区字段，推断标注需人工复核'),
    _tag('RCA19', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚增或虚减…收入利润」'),
    _tag('RCA19', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「定期报告虚假记载」'),
    # ---- RCA20 航天通信 ----
    _tag('RCA20', 'region', 'REG_OTHER', 'llm_inferred', '中', '当事人为北京注册企业，库内无地区字段，推断标注需人工复核'),
    _tag('RCA20', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚构采购销售、虚构研发业务」'),
    _tag('RCA20', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「年报虚假记载」'),
    _tag('RCA20', 'case_nature', 'NAT_AUDIT', 'llm_from_db', '中', 'summary「子公司失控与内控缺陷」；case_sanction 瑞华所被罚'),
    # ---- RCA21 高德信 ----
    _tag('RCA21', 'region', 'REG_GD', 'llm_inferred', '高', 'party「深圳市高德信通信股份有限公司」名称含深圳；库内无地区字段，名称可验证'),
    _tag('RCA21', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「虚构商企互联网接入…伪造家庭宽带用户数据…虚增营业收入」'),
    _tag('RCA21', 'case_nature', 'NAT_DISCLOSE', 'llm_from_db', '高', 'violation「年报虚假记载构成信息披露违法行为」'),
    # ---- RCA22 中兴财光华—博天环境 ----
    _tag('RCA22', 'region', 'REG_BJ', 'llm_inferred', '高', 'party「中兴财光华会计师事务所」住所北京市西城区；库内无地区字段，溯源文书载明'),
    _tag('RCA22', 'case_nature', 'NAT_AUDIT', 'llm_from_db', '高', 'summary「未保持职业怀疑…出具标准无保留意见」'),
    _tag('RCA22', 'case_nature', 'NAT_FRAUD', 'llm_from_db', '高', 'summary「博天环境伪造验工计价原始凭证虚增建造收入」'),
    # ---- RCA23 北京义林奥 ----
    _tag('RCA23', 'region', 'REG_BJ', 'llm_inferred', '高', 'party「北京义林奥会计师事务所」名称含北京；库内无地区字段，名称可验证'),
    _tag('RCA23', 'case_nature', 'NAT_AUDIT', 'llm_from_db', '高', 'summary「144份审计报告无任何形式的审计工作底稿、未履行必要审计程序」'),
    # ---- RCA24 深圳中炘国际 ----
    _tag('RCA24', 'region', 'REG_GD', 'llm_inferred', '高', 'party「深圳中炘国际会计师事务所」名称含深圳；库内无地区字段，名称可验证'),
    _tag('RCA24', 'case_nature', 'NAT_AUDIT', 'llm_from_db', '高', 'summary「函证过程失控、审计程序严重缺失、未编制完成底稿」'),
    _tag('RCA24', 'case_nature', 'NAT_ACCOUNT', 'llm_from_db', '中', 'violation「成双工业虚列研发费用、会计资料不真实」'),
)


def _ltag(version_id: str, dimension: str, value_id: str, basis: str,
          confidence: str = "高") -> EntityTag:
    """法规版本标注：依据版本标签、状态、年代及案例引用关系，规则化生成。"""
    return EntityTag("law_version", version_id, dimension, value_id,
                     "llm_from_db", confidence, basis, LAW_MODEL, LAW_ANNOTATED_AT)


# 法规版本标注：维度只借 case_nature（这部法管什么违法性质），不新增维度，
# 让案例与当年适用的法规版本靠同一个 value_id 精确连通。era 维度随标签瘦身移除。
LAW_ANNOTATIONS: Tuple[EntityTag, ...] = (
    # 证券法 1999 施行版：案例 RCA01 等 1 条引用；信息披露 + 财务造假
    _ltag("L09@1999-07-01", "case_nature", "NAT_DISCLOSE", "证券法1999年施行版含信息披露与虚假陈述责任；案例 RCA01 引用该版本"),
    # 证券法 2004 第一次修正
    _ltag("L09@2004-08-28", "case_nature", "NAT_DISCLOSE", "证券法2004年修正沿用信息披露与虚假陈述条款"),
    # 证券法 2005 第一次修订：19 条案例引用，覆盖最广
    _ltag("L09@2006-01-01", "case_nature", "NAT_DISCLOSE", "2005年大修确立信息披露制度；20 案中 19 条 violation 引用此版本"),
    _ltag("L09@2006-01-01", "case_nature", "NAT_FRAUD", "证券法2005年版虚假陈述、欺诈发行条款被用于财务造假定性"),
    # 证券法 2013 第二次修正
    _ltag("L09@2013-06-29", "case_nature", "NAT_DISCLOSE", "证券法2013年修正涉及信息披露与投资者保护"),
    # 证券法 2014 第三次修正
    _ltag("L09@2014-08-31", "case_nature", "NAT_DISCLOSE", "证券法2014年修正聚焦信息披露与监管处罚"),
    # 证券法 2019 第二次修订：3 条案例引用，现行有效
    _ltag("L09@2020-03-01", "case_nature", "NAT_DISCLOSE", "2019年大修强化信息披露与欺诈发行责任；3 条 violation 引用此版本"),
    _ltag("L09@2020-03-01", "case_nature", "NAT_FRAUD", "证券法2019年版欺诈发行、财务造假处罚条款"),
    # 股票发行与交易管理暂行条例 1993：2 条案例引用
    _ltag("L10@1993-04-22", "case_nature", "NAT_FRAUD", "股票条例1993年版禁止虚假陈述与操纵市场；2 条 violation 引用此版本"),
    # 会计法 4 版
    _ltag("L02@1993-12-29", "case_nature", "NAT_ACCOUNT", "会计法1993年修正版规范会计资料真实性；1 条 violation 引用"),
    _ltag("L02@2000-07-01", "case_nature", "NAT_ACCOUNT", "会计法1999年修订强化会计核算与会计资料真实；1 条 violation 引用"),
    _ltag("L02@2000-07-01", "case_nature", "NAT_FRAUD", "1999年版对伪造会计凭证、虚假财务报告的禁止性规定"),
    _ltag("L02@2017-11-04", "case_nature", "NAT_ACCOUNT", "会计法2017年修正版延续会计资料真实性要求；1 条 violation 引用"),
    _ltag("L02@2024-07-01", "case_nature", "NAT_ACCOUNT", "会计法2024年修正，现行有效"),
    # 审计法 3 版
    _ltag("L01@1995-01-01", "case_nature", "NAT_AUDIT", "审计法1994年制定版确立国家审计职责"),
    _ltag("L01@2006-05-01", "case_nature", "NAT_AUDIT", "审计法2006年修正强化审计程序与责任"),
    _ltag("L01@2022-01-01", "case_nature", "NAT_AUDIT", "审计法2021年修订，现行有效"),
    # 注册会计师法 3 版：2 条案例引用 2014 版
    _ltag("L03@1994-01-01", "case_nature", "NAT_AUDIT", "注册会计师法1993年制定版规范审计执业"),
    _ltag("L03@2014-08-31", "case_nature", "NAT_AUDIT", "注册会计师法2014年修正，2 条 violation 引用；审计未勤勉尽责定性依据"),
    _ltag("L03@2026-06-26", "case_nature", "NAT_AUDIT", "注册会计师法2026年修改决定，尚未生效"),
)


def load() -> SeedBundle:
    return SeedBundle(
        tag_values=list(VALUES),
        entity_tags=list(ANNOTATIONS) + list(LAW_ANNOTATIONS),
    )
