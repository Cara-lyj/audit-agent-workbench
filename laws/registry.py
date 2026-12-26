"""法规登记处：以源码形式声明法规元数据与生命周期事件。

设计原则：
1. 登记处只保存元数据和版本指针，不保存法规正文；
2. 每个挂有全文的事件 source 指向 data/laws_raw/ 下的独立原文文件；
3. 新增法规或版本，只需在此追加 LawSpec 并放入对应原文文件；
4. 日期为 YYYY-MM-DD，事件在 spec 中按时间倒序声明，由 validator 复核。

审计类别取自 validator.VALID_CATEGORIES，便于前端按审计场景筛选。
"""
from dataclasses import dataclass
from typing import Optional, Tuple

VALID_EVENT_TYPES = {"发布", "制定", "修正", "修订", "施行", "废止", "决定"}


@dataclass(frozen=True)
class EventSpec:
    """生命周期事件声明。source 为空表示该节点没有单独收录的全文。"""

    date: str
    event_type: str
    label: str
    summary: str
    source: Optional[str] = None
    promulgation: str = ""
    effective: str = ""
    doc_source: str = ""


@dataclass(frozen=True)
class LawSpec:
    """法规声明。events 按时间倒序。"""

    id: str
    name: str
    short: str
    category: str
    issue: str
    purpose: str
    latest: str
    events: Tuple[EventSpec, ...]


REGISTRY: Tuple[LawSpec, ...] = (
    LawSpec(
        id="L01",
        name="中华人民共和国审计法",
        short="审计法",
        category="审计核心",
        issue="1994年8月31日",
        purpose="确立国家审计监督制度，规定审计机关职责、权限和程序，是审计工作的根本依据。",
        latest="现行版：2021年修正，2022年1月1日施行",
        events=(
            EventSpec(
                date="2022-01-01",
                event_type="施行",
                label="2021年修正版施行",
                summary="第二次修正后的审计法施行，强化审计监督全覆盖、审计结果运用和整改责任。",
                source="L01_审计法.md",
                promulgation="1994年8月31日通过；2021年10月23日第二次修正",
                effective="2022年1月1日",
                doc_source="https://www.audit.gov.cn/n11/n10165075/n10165092/c10194218/content.html",
            ),
            EventSpec(date="2021-10-23", event_type="修正", label="第二次修正通过",
                      summary="第十三届全国人大常委会第三十一次会议通过修改决定，国家主席令第一〇〇号公布。"),
            EventSpec(date="2006-05-01", event_type="施行", label="2006年修正版施行",
                      summary="第一次修正后的审计法施行，完善审计监督范围、权限和程序。"),
            EventSpec(date="2006-02-28", event_type="修正", label="第一次修正通过",
                      summary="第十届全国人大常委会第二十次会议通过修改决定。"),
            EventSpec(date="1995-01-01", event_type="施行", label="审计法正式施行",
                      summary="新中国第一部审计专门法律生效，同时废止1988年国务院发布的《中华人民共和国审计条例》。"),
            EventSpec(date="1994-08-31", event_type="发布", label="通过并公布",
                      summary="第八届全国人大常委会第九次会议通过，主席令第三十二号公布。"),
        ),
    ),
    LawSpec(
        id="L02",
        name="中华人民共和国会计法",
        short="会计法",
        category="审计核心",
        issue="1985年1月21日",
        purpose="规范会计核算与会计监督，保证会计资料真实完整，是财务审计与会计信息质量检查的基本依据。",
        latest="现行版：2024年修正，修改决定自2024年7月1日施行",
        events=(
            EventSpec(
                date="2024-07-01",
                event_type="修正",
                label="2024年修改决定施行",
                summary="第三次修正加大会计造假处罚力度，补强内部控制、信用记录和保密义务规定。",
                source="L02b_会计法_2024.md",
                promulgation="1985年1月21日通过；2024年6月28日第三次修正",
                effective="修改决定自2024年7月1日施行；法律文本原施行日期为2000年7月1日",
                doc_source="https://www.jingtai.gov.cn/zfxxgk/bmhxzxxgk/xzfzcbmzsjgml/xsjj/zfxxgkzd/zfxxgkzd/art/2026/art_5f5e095607cd44c98890d98f15a24659.html",
            ),
            EventSpec(date="2024-06-28", event_type="修正", label="第三次修正通过",
                      summary="第十四届全国人大常委会第十次会议通过修改决定，共修改十七条。"),
            EventSpec(
                date="2017-11-04",
                event_type="修正",
                label="第二次修正施行",
                summary="取消会计从业资格许可，改为会计人员应具备从事会计工作所需要的专业能力。",
                source="L02_会计法.md",
                promulgation="1999年10月31日修订；2017年11月4日第二次修正",
                effective="2017年11月4日（修改决定自公布之日起施行）",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国会计法",
            ),
            EventSpec(
                date="2000-07-01",
                event_type="施行",
                label="1999年修订版施行",
                summary="全面修订后的会计法施行；银广夏案1999年后的行为适用该版本第十三条。",
                source="L02_会计法_1999.md",
                promulgation="1985年1月21日通过；1999年10月31日修订",
                effective="2000年7月1日",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国会计法_(1999年)",
            ),
            EventSpec(date="1999-10-31", event_type="修订", label="全面修订",
                      summary="第九届全国人大常委会第十二次会议全面修订，强化单位负责人责任和会计监督。"),
            EventSpec(
                date="1993-12-29",
                event_type="修正",
                label="第一次修正",
                summary="第八届全国人大常委会第五次会议修正；银广夏案1998年行为适用该版本第十条。",
                source="L02_会计法_1993.md",
                promulgation="1985年1月21日通过；1993年12月29日第一次修正",
                effective="1993年12月29日",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国会计法_(1993年)",
            ),
            EventSpec(date="1985-05-01", event_type="施行", label="会计法正式施行",
                      summary="我国第一部会计专门法律施行，会计工作开始有法可依。"),
            EventSpec(date="1985-01-21", event_type="发布", label="通过并公布",
                      summary="第六届全国人大常委会第九次会议通过《中华人民共和国会计法》。"),
        ),
    ),
    LawSpec(
        id="L03",
        name="中华人民共和国注册会计师法",
        short="注册会计师法",
        category="审计核心",
        issue="1993年10月31日",
        purpose="规范注册会计师考试注册、业务范围和执业规则，是社会审计与事务所监管的法律依据。",
        latest="现行版：2014年修正；2026年修改决定将于2027年1月1日施行",
        events=(
            EventSpec(date="2026-06-26", event_type="决定", label="2026年修改决定公布（尚未施行）",
                      summary="第十四届全国人大常委会第二十三次会议通过修改决定，强化诚信建设、执业准则与责任追究，自2027年1月1日起施行。当前有效文本仍为2014年修正版。"),
            EventSpec(
                date="2014-08-31",
                event_type="修正",
                label="2014年修正施行",
                summary="第十二届全国人大常委会第十次会议修改五部法律的决定，完善事务所组织形式与监管。",
                source="L03_注册会计师法.md",
                promulgation="1993年10月31日通过；2014年8月31日修正",
                effective="2014年8月31日",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国注册会计师法",
            ),
            EventSpec(date="1994-01-01", event_type="施行", label="注册会计师法正式施行",
                      summary="社会审计法律制度正式确立，注册会计师行业进入规范化发展阶段。"),
            EventSpec(date="1993-10-31", event_type="发布", label="通过并公布",
                      summary="第八届全国人大常委会第四次会议通过《中华人民共和国注册会计师法》。"),
        ),
    ),
    LawSpec(
        id="L04",
        name="中华人民共和国预算法",
        short="预算法",
        category="财政审计",
        issue="1994年3月22日",
        purpose="规范政府收支行为、强化预算约束和监督，是预算执行审计与决算审计的核心依据。",
        latest="现行版：2018年修正并施行",
        events=(
            EventSpec(
                date="2018-12-29",
                event_type="修正",
                label="2018年修正施行",
                summary="第十三届全国人大常委会第七次会议修改五部法律的决定，自公布之日起施行。",
                source="L04_预算法.md",
                promulgation="1994年3月22日通过；2018年12月29日第二次修正",
                effective="2018年12月29日（公布之日起施行）",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国预算法",
            ),
            EventSpec(date="2015-01-01", event_type="施行", label="2014年修订版施行",
                      summary="新预算法确立全口径预算、预算公开、跨年度平衡和地方政府债务限额管理制度。"),
            EventSpec(date="2014-08-31", event_type="修订", label="第一次修正（新预算法）",
                      summary="第十二届全国人大常委会第十次会议通过修改决定，被称为「新预算法」。"),
            EventSpec(date="1995-01-01", event_type="施行", label="预算法正式施行",
                      summary="第一部规范政府预算行为的法律生效实施。"),
            EventSpec(date="1994-03-22", event_type="发布", label="通过并公布",
                      summary="第八届全国人民代表大会第二次会议通过，主席令第二十一号公布。"),
        ),
    ),
    LawSpec(
        id="L05",
        name="中华人民共和国公司法",
        short="公司法",
        category="企业治理",
        issue="1993年12月29日",
        purpose="规范公司设立、组织机构与股东权利义务，是企业治理、关联交易和投资审计的重要依据。",
        latest="现行版：2023年修订，2024年7月1日施行",
        events=(
            EventSpec(
                date="2024-07-01",
                event_type="施行",
                label="2023年修订版施行",
                summary="新公司法完善注册资本认缴期限、股东出资责任和公司治理结构，共十五章二百六十六条。",
                source="L05_公司法.md",
                promulgation="1993年12月29日通过；2023年12月29日第二次修订",
                effective="2024年7月1日",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国公司法_(2023年)",
            ),
            EventSpec(date="2023-12-29", event_type="修订", label="全面修订通过",
                      summary="第十四届全国人大常委会第七次会议全面修订，是1993年以来幅度最大的一次修改。"),
            EventSpec(date="2018-10-26", event_type="修正", label="股份回购条款修正",
                      summary="第十三届全国人大常委会第六次会议修改股份回购相关规定。"),
            EventSpec(date="2014-03-01", event_type="施行", label="2013年修正版施行",
                      summary="注册资本认缴登记制全面推行。"),
            EventSpec(date="2013-12-28", event_type="修正", label="注册资本制度改革",
                      summary="取消最低注册资本限制，实行认缴登记制。"),
            EventSpec(date="2006-01-01", event_type="施行", label="2005年修订版施行",
                      summary="完善公司治理、股东知情权与董监高义务责任。"),
            EventSpec(date="2005-10-27", event_type="修订", label="第一次修订",
                      summary="第十届全国人大常委会第十八次会议全面修订。"),
            EventSpec(date="1994-07-01", event_type="施行", label="公司法正式施行",
                      summary="确立有限责任公司和股份有限公司两种主要形式。"),
            EventSpec(date="1993-12-29", event_type="发布", label="通过并公布",
                      summary="第八届全国人大常委会第五次会议通过。"),
        ),
    ),
    LawSpec(
        id="L06",
        name="中华人民共和国招标投标法",
        short="招标投标法",
        category="采购工程",
        issue="1999年8月30日",
        purpose="规范招标投标活动、保护国家利益和社会公共利益，是采购与工程审计的核心法律依据。",
        latest="现行版：2017年修正，2017年12月28日施行",
        events=(
            EventSpec(
                date="2017-12-28",
                event_type="施行",
                label="2017年修正版施行",
                summary="第十二届全国人大常委会第三十一次会议修正，调整招标投标监督职责表述。",
                source="L06_招标投标法.md",
                promulgation="1999年8月30日通过；2017年12月27日修正",
                effective="2017年12月28日",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国招标投标法",
            ),
            EventSpec(date="2017-12-27", event_type="修正", label="修改决定公布",
                      summary="主席令第八十六号公布修改招标投标法、计量法的决定。"),
            EventSpec(date="2000-01-01", event_type="施行", label="招标投标法正式施行",
                      summary="工程与采购招标投标活动进入规范化阶段。"),
            EventSpec(date="1999-08-30", event_type="发布", label="通过并公布",
                      summary="第九届全国人大常委会第十一次会议通过，主席令第二十一号公布。"),
        ),
    ),
    LawSpec(
        id="L07",
        name="中华人民共和国税收征收管理法",
        short="税收征管法",
        category="财税合规",
        issue="1992年9月4日",
        purpose="规范税务登记、申报、征收、检查和法律责任，是税务合规审计与财税核查的基本依据。",
        latest="现行版：2015年第三次修正",
        events=(
            EventSpec(
                date="2015-04-24",
                event_type="修正",
                label="第三次修正施行",
                summary="第十二届全国人大常委会第十四次会议修正，自公布之日起施行。",
                source="L07_税收征管法.md",
                promulgation="1992年9月4日通过；2015年4月24日第三次修正",
                effective="2015年4月24日（公布之日起施行）；法律文本原施行日期为2001年5月1日",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国税收征收管理法",
            ),
            EventSpec(date="2013-06-29", event_type="修正", label="第二次修正",
                      summary="第十二届全国人大常委会第三次会议修改十二部法律的决定。"),
            EventSpec(date="2001-05-01", event_type="施行", label="2001年修订版施行",
                      summary="强化税收保全、强制执行和纳税人权利保护。"),
            EventSpec(date="2001-04-28", event_type="修订", label="全面修订",
                      summary="第九届全国人大常委会第二十一次会议全面修订。"),
            EventSpec(date="1995-02-28", event_type="修正", label="第一次修正",
                      summary="第八届全国人大常委会第十二次会议修正，配合分税制改革。"),
            EventSpec(date="1993-01-01", event_type="施行", label="税收征管法正式施行",
                      summary="税收征收管理基本制度开始实施。"),
            EventSpec(date="1992-09-04", event_type="发布", label="通过并公布",
                      summary="第七届全国人大常委会第二十七次会议通过。"),
        ),
    ),
    LawSpec(
        id="L08",
        name="企业内部控制基本规范",
        short="内控基本规范",
        category="内部控制",
        issue="2008年6月28日",
        purpose="确立内部控制五要素框架，是内部控制审计、内控评价与流程风险检查的核心依据。",
        latest="2009年7月1日起在上市公司范围施行",
        events=(
            EventSpec(
                date="2009-07-01",
                event_type="施行",
                label="基本规范正式施行",
                summary="首先在上市公司范围施行，鼓励非上市大中型企业执行，共七章五十条。",
                source="L08_内控基本规范.md",
                promulgation="财政部等五部委财会〔2008〕7号，文件落款2008年5月22日",
                effective="2009年7月1日",
                doc_source="http://fgk.mof.gov.cn/ui/src/views/law_html/64453.html",
            ),
            EventSpec(date="2008-06-28", event_type="发布", label="五部委联合发布",
                      summary="财政部、证监会、审计署、银监会、保监会联合发布我国第一部企业内部控制基本规范。"),
        ),
    ),
    LawSpec(
        id="L09",
        name="中华人民共和国证券法",
        short="证券法",
        category="资本市场",
        issue="1998年12月29日",
        purpose="规范证券发行与交易、信息披露和证券服务机构责任，是上市公司审计与资本市场违法案件定性的核心依据。",
        latest="现行版：2019年第二次修订，2020年3月1日施行",
        events=(
            EventSpec(
                date="2020-03-01",
                event_type="施行",
                label="2019年第二次修订版施行",
                summary="全面推行注册制，强化信息披露与投资者保护，大幅提高财务造假和中介失职的罚款上限。",
                source="L09_证券法_2019.md",
                promulgation="1998年12月29日通过；2019年12月28日第二次修订",
                effective="2020年3月1日",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国证券法_(2019年)",
            ),
            EventSpec(date="2019-12-28", event_type="修订", label="第二次修订通过",
                      summary="第十三届全国人大常委会第十五次会议全面修订，共十四章二百二十六条。"),
            EventSpec(date="2014-08-31", event_type="修正", label="第三次修正",
                      summary="根据修改保险法等五部法律的决定第三次修正；"
                             "决定原文「本决定自公布之日起施行」，故自 2014-08-31 当日生效，"
                             "此后至 2019 年第二次修订施行前，证券法的有效文本为此版本。"
                             "本次修正对证券法仅修改第八十九条、第九十条、第九十一条、"
                             "第一百零八条、第一百三十一条第二款、第二百一十三条，"
                             "本处条文引自 2005 年修订版全文（案例引用的条款不在本次修改范围内）。",
                      source="L09_证券法_2005.md",
                      promulgation="1998年12月29日通过；2014年8月31日第三次修正",
                      effective="2014年8月31日",
                      doc_source="http://www.npc.gov.cn/zgrdw/npc/lfzt/rlyw/2015-04/23/content_1934291.htm"),
            EventSpec(date="2013-06-29", event_type="修正", label="第二次修正",
                      summary="根据修改文物保护法等十二部法律的决定第二次修正；"
                             "其对证券法的修改随 2014-08-31 第三次修正决定一并施行。",
                      effective="2014年8月31日"),
            EventSpec(
                date="2006-01-01",
                event_type="施行",
                label="2005年第一次修订版施行",
                summary="扩大证券法适用范围，引入保荐制度；康美药业、正中珠江、中兴财光华案当年适用该版本。",
                source="L09_证券法_2005.md",
                promulgation="1998年12月29日通过；2005年10月27日第一次修订",
                effective="2006年1月1日",
                doc_source="https://zh.wikisource.org/wiki/中华人民共和国证券法_(2005年)",
            ),
            EventSpec(date="2005-10-27", event_type="修订", label="第一次修订通过",
                      summary="第十届全国人大常委会第十八次会议全面修订，共十二章二百四十条。"),
            EventSpec(date="2004-08-28", event_type="修正", label="第一次修正",
                      summary="第十届全国人大常委会第十一次会议第一次修正，调整股票溢价发行与债券上市核准表述。"),
            EventSpec(date="1999-07-01", event_type="施行", label="证券法正式施行",
                      summary="中国资本市场第一部专门法律生效；银广夏案当年依据该法第一百七十七条。"),
            EventSpec(date="1998-12-29", event_type="发布", label="通过并公布",
                      summary="第九届全国人大常委会第六次会议通过。"),
        ),
    ),
    LawSpec(
        id="L10",
        name="股票发行与交易管理暂行条例",
        short="股票条例",
        category="资本市场",
        issue="1993年4月22日",
        purpose="证监会成立初期规范股票发行与交易行为的行政法规，是早期财务造假案件（如银广夏）的定性依据，现已废止。",
        latest="已废止：银广夏案当年适用，现行证券法已取代其核心规则",
        events=(
            EventSpec(
                date="1993-04-22",
                event_type="发布",
                label="国务院发布施行",
                summary="国务院令第112号发布，自发布之日起施行；银广夏案当年适用第七十四条等规定。",
                source="L10_股票条例_1993.md",
                promulgation="国务院令第112号",
                effective="1993年4月22日",
                doc_source="https://zh.wikisource.org/wiki/股票发行与交易管理暂行条例",
            ),
        ),
    ),
)
