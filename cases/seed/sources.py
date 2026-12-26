"""溯源文书种子数据（文本层）。

所有官方文书元数据集中在此：处罚决定书、法律文本、审计准则等。
每条 law_version / case_record 通过 source_id 指向本文件的一条记录，
实现「事实 → 原始文书」可溯源。原文按 doc_no 到发布机关官网检索。
"""

from __future__ import annotations

from .common import SeedBundle, SeedSource

URL_CSRC = "https://www.csrc.gov.cn/csrc/c101928/"
SRC_NOTE = "文号与日期取自处罚机关公开文书或上市公司公告，原文按文号在官网检索。"

SOURCES = [
    SeedSource(
        id="S-CSRC-KM",
        title="中国证监会行政处罚决定书（康美药业股份有限公司、马兴田、许冬瑾等22名责任人员）",
        doc_no="〔2020〕24号",
        issuer="中国证券监督管理委员会",
        issued_on="2020-05-13",
        url="https://www.csrc.gov.cn/csrc/c101928/c1042341/content.shtml",
        doc_type="行政处罚决定",
        note="案件事实、证据、当年适用法条均取自该决定书",
    ),
    SeedSource(
        id="S-CSRC-ZZ",
        title="中国证监会行政处罚决定书（广东正中珠江会计师事务所、杨文蔚、张静璃、刘清、苏创升）",
        doc_no="〔2021〕11号",
        issuer="中国证券监督管理委员会",
        issued_on="2021-02-18",
        url="https://www.csrc.gov.cn/csrc/c101928/c9a654df415374f6aa6a1a5e46e4e8221/content.shtml",
        doc_type="行政处罚决定",
        note="审计机构未勤勉尽责；审计程序缺陷与证据清单取自该决定书",
    ),
    SeedSource(
        id="S-CSRC-YGX",
        title="中国证监会行政处罚决定书（银广夏）",
        doc_no="证监罚字[2002]10号",
        issuer="中国证券监督管理委员会",
        issued_on="2002-04-23",
        url="https://www.csrc.gov.cn/csrc/c101928/c1043637/content.shtml",
        doc_type="行政处罚决定",
        note="1998—2001年造假；明确引用1993年修订《会计法》与1999年修订《会计法》",
    ),
    SeedSource(
        id="S-CSRC-ZX",
        title="中国证监会行政处罚决定书（中兴财光华会计师事务所、杨海龙、王雅栋）",
        doc_no="〔2021〕52号",
        issuer="中国证券监督管理委员会",
        issued_on="2021-07-22",
        url="https://www.csrc.gov.cn/csrc/c101928/c1560152/content.shtml",
        doc_type="行政处罚决定",
        note="斯太尔2016年审计未勤勉尽责；含审计准则逐条违反情况",
    ),
    SeedSource(
        id="S-MOF-CAS",
        title="中国注册会计师审计准则第1141号——财务报表审计中与舞弊相关的责任（财会〔2010〕21号）",
        doc_no="财会〔2010〕21号",
        issuer="财政部",
        issued_on="2010-11-01",
        url="https://www.mof.gov.cn/zhengwuxinxi/caizhengwengao/2011wg/wg201102/201103/t20110304_521202.htm",
        doc_type="审计准则",
        note="中兴财光华案引用第十三条",
    ),
    # ===== RCA05—RCA24 案例文书 =====
    # ---- RCA05 ----
    SeedSource(
        id='S-CSRC-M05',
        title='行政处罚决定书/通报（康得新复合材料集团股份有限公司）〔2020〕71号',
        doc_no='〔2020〕71号',
        issuer='中国证券监督管理委员会',
        issued_on='2020-09-24',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA06 ----
    SeedSource(
        id='S-CSRC-M06',
        title='行政处罚决定书/通报（瑞幸咖啡（中国）有限公司）财政部会计信息质量检查通报（2020-07-31）；市场监管总局2020-09-22；证监会〔2020〕99号、100号',
        doc_no='财政部会计信息质量检查通报（2020-07-31）；市场监管总局2020-09-22；证监会〔2020〕99号、100号',
        issuer='财政部 / 市场监管总局 / 中国证券监督管理委员会',
        issued_on='2020-07-31',
        url='http://kjs.mof.gov.cn/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA07 ----
    SeedSource(
        id='S-CSRC-M07',
        title='行政处罚决定书/通报（乐视网信息技术（北京）股份有限公司）〔2021〕16号',
        doc_no='〔2021〕16号',
        issuer='中国证监会北京监管局',
        issued_on='2021-04-12',
        url='https://www.csrc.gov.cn/beijing/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA08 ----
    SeedSource(
        id='S-CSRC-M08',
        title='行政处罚决定书/通报（獐子岛集团股份有限公司）〔2020〕29号',
        doc_no='〔2020〕29号',
        issuer='中国证券监督管理委员会',
        issued_on='2020-06-29',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA09 ----
    SeedSource(
        id='S-CSRC-M09',
        title='行政处罚决定书/通报（湖南尔康制药股份有限公司）〔2018〕2号',
        doc_no='〔2018〕2号',
        issuer='湖南证监局',
        issued_on='2018-06-13',
        url='https://www.csrc.gov.cn/hunan/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA10 ----
    SeedSource(
        id='S-CSRC-M10',
        title='行政处罚决定书/通报（江苏雅百特科技股份有限公司）〔2017〕102号',
        doc_no='〔2017〕102号',
        issuer='中国证券监督管理委员会',
        issued_on='2017-12-15',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA11 ----
    SeedSource(
        id='S-CSRC-M11',
        title='行政处罚决定书/通报（上海大智慧股份有限公司）〔2016〕88号',
        doc_no='〔2016〕88号',
        issuer='中国证券监督管理委员会',
        issued_on='2016-07-20',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA12 ----
    SeedSource(
        id='S-CSRC-M12',
        title='行政处罚决定书/通报（浙江万好万家文化股份有限公司）〔2018〕32号',
        doc_no='〔2018〕32号',
        issuer='中国证券监督管理委员会',
        issued_on='2018-04-11',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA13 ----
    SeedSource(
        id='S-CSRC-M13',
        title='行政处罚决定书/通报（云南绿大地生物科技股份有限公司）〔2013〕23号',
        doc_no='〔2013〕23号',
        issuer='中国证券监督管理委员会',
        issued_on='2013-05-13',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA14 ----
    SeedSource(
        id='S-CSRC-M14',
        title='行政处罚决定书/通报（万福生科（湖南）农业开发股份有限公司）〔2013〕47号',
        doc_no='〔2013〕47号',
        issuer='中国证券监督管理委员会',
        issued_on='2013-10-22',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA15 ----
    SeedSource(
        id='S-CSRC-M15',
        title='行政处罚决定书/通报（新疆中基实业股份有限公司）〔2014〕68号',
        doc_no='〔2014〕68号',
        issuer='中国证券监督管理委员会',
        issued_on='2014-07-07',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA16 ----
    SeedSource(
        id='S-CSRC-M16',
        title='行政处罚决定书/通报（广东风华高新科技股份有限公司）〔2019〕13号',
        doc_no='〔2019〕13号',
        issuer='广东证监局',
        issued_on='2019-11-22',
        url='https://www.csrc.gov.cn/guangdong/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA17 ----
    SeedSource(
        id='S-CSRC-M17',
        title='行政处罚决定书/通报（广东紫晶信息存储技术股份有限公司）〔2023〕30号',
        doc_no='〔2023〕30号',
        issuer='中国证券监督管理委员会',
        issued_on='2023-04-18',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA18 ----
    SeedSource(
        id='S-CSRC-M18',
        title='行政处罚决定书/通报（泽达易盛（天津）科技股份有限公司）〔2023〕29号',
        doc_no='〔2023〕29号',
        issuer='中国证券监督管理委员会',
        issued_on='2023-04-21',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA19 ----
    SeedSource(
        id='S-CSRC-M19',
        title='行政处罚决定书/通报（金通灵科技集团股份有限公司）〔2023〕13号',
        doc_no='〔2023〕13号',
        issuer='江苏证监局',
        issued_on='2023-12-25',
        url='https://www.csrc.gov.cn/jiangsu/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA20 ----
    SeedSource(
        id='S-CSRC-M20',
        title='行政处罚决定书/通报（航天通信控股集团股份有限公司）〔2023〕9号',
        doc_no='〔2023〕9号',
        issuer='中国证券监督管理委员会',
        issued_on='2023-02-15',
        url='https://www.csrc.gov.cn/csrc/c101928/',
        doc_type="行政处罚决定",
        note=SRC_NOTE,
    ),
    # ---- RCA21—RCA24（2026-12-07 增补，均取自官网原文核实） ----
    SeedSource(
        id='S-CSRC-M21',
        title='中国证券监督管理委员会深圳监管局行政处罚决定书（深圳市高德信通信股份有限公司）',
        doc_no='〔2024〕26号',
        issuer='中国证券监督管理委员会深圳监管局',
        issued_on='2024-12-27',
        url='https://www.csrc.gov.cn/shenzhen/c104320/c7533359/content.shtml',
        doc_type="行政处罚决定",
        note="四年虚增收入与欺诈发行分别处罚；法条为2019年修订《证券法》第七十八条、第一百九十七条、第十九条、第一百八十一条、第二百二十一条",
    ),
    SeedSource(
        id='S-CSRC-M22',
        title='财政部行政处罚事项决定书（中兴财光华会计师事务所，博天环境2021年度审计）',
        doc_no='财监法〔2023〕109号',
        issuer='中华人民共和国财政部',
        issued_on='2023-06-08',
        url='https://www.mof.gov.cn/gp/xxgkml/jdjcj/202306/t20230614_3890460.htm',
        doc_type="行政处罚决定",
        note="PPP项目伪造验工计价与债权债务转让协议；依据《注册会计师法》第三十九条处罚",
    ),
    SeedSource(
        id='S-CSRC-M23',
        title='财政部会计信息质量检查公告（第四十五号）典型案例（一）北京义林奥会计师事务所',
        doc_no='财政部会计信息质量检查公告（第四十五号）',
        issuer='中华人民共和国财政部（北京市财政局处罚）',
        issued_on='2024-03-13',
        url='https://m.mof.gov.cn/czxw/202403/t20240321_3931085.htm',
        doc_type="检查公告",
        note="144份审计报告无审计工作底稿；吊销执业许可、没收95.5万元并处5倍罚款477.5万元",
    ),
    SeedSource(
        id='S-CSRC-M24',
        title='财政部财会监督检查公告（第四十七号）典型案例（二）深圳中炘国际会计师事务所',
        doc_no='财政部财会监督检查公告（第四十七号）',
        issuer='中华人民共和国财政部',
        issued_on='2025-02-08',
        url='http://czj.yanbian.gov.cn/yw/czgg/202502/t20250210_509474.html',
        doc_type="检查公告",
        note="成双工业私刻28家公章虚假回函、事务所函证过程失控；没收40.7万元、罚款122.1万元并吊销执业许可",
    ),
]


def load() -> SeedBundle:
    return SeedBundle(sources=list(SOURCES))
