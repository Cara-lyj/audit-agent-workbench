"""端到端审计问答金标准任务集（50 条）。

借鉴 CoDA-Bench 的做法：任务 + 可复现评分。每条任务定义：
    question          用户会怎么问（口语化，含不同说法，测路由鲁棒性）
    expect_tools      期望调用的工具（子集命中即算通过）
    expect_cases      期望命中的案例编号
    expect_laws       期望出现的法规关键词（如"证券法"）
    expect_keywords   答案里必须出现的关键要素（法条版本、金额、处罚数字等）
    expect_intent     期望路由意图（可选，测本体归一是否把问题带对路）
    expect_tool_order 期望的工具调用先后（可选，按顺序子序列匹配）
    forbid_tools      不该调用的工具（可选，测误调）
    expect_tables     工具 SQL 必须命中的物理表（可选，测 SQL 是否落到事实源）
    category          任务类别，用于分组统计

评分口径（见 experiments/eval_benchmark.py）：
    工具链命中       期望工具都调用、无禁调工具、顺序与 SQL 表命中均满足
    案例召回         期望案例出现在证据里
    要素命中         关键要素出现在答案文本里
    路由命中         expect_intent 指定时，实际意图必须一致
    综合通过         四项全中

任务覆盖 7 类：法规溯源 / 案例事实 / 属性标签 / 处罚 / 客户库检测 / 综合 / 陷阱；
第 34–50 题补入 2023–2025 新案例（RCA21–RCA24），并把"工具链是否正确"
从子集命中升级为顺序 + 禁调 + SQL 表三重校验，供换模型时横向比较。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple


@dataclass(frozen=True)
class Task:
    id: str
    category: str
    question: str
    expect_tools: Tuple[str, ...] = ()
    expect_cases: Tuple[str, ...] = ()
    expect_laws: Tuple[str, ...] = ()
    expect_keywords: Tuple[str, ...] = ()
    expect_intent: str = ""
    expect_tool_order: Tuple[str, ...] = ()
    forbid_tools: Tuple[str, ...] = ()
    expect_tables: Tuple[str, ...] = ()
    note: str = ""


TASKS: List[Task] = [
    # ---- 一、法规溯源（当年适用版本）------------------------------------ #
    Task("L01", "法规溯源", "康美药业当年依据哪一版证券法？",
         expect_tools=("law_timeline",), expect_cases=("RCA01",),
         expect_laws=("证券法",), expect_keywords=("2005",),
         note="典型问法：点名案例 + 问当年版本"),
    Task("L02", "法规溯源", "2019年新版证券法和当时的旧版有什么变化？",
         expect_tools=("law_timeline",), expect_laws=("证券法",),
         expect_keywords=("2019",),
         note="不点名案例，直接问版本沿革"),
    Task("L03", "法规溯源", "银广夏那个案子适用的是哪版会计法？",
         expect_tools=("law_timeline", "case_detail"), expect_cases=("RCA02",),
         expect_laws=("会计法",), expect_keywords=("1993", "1999"),
         note="跨版本案例：1998行为适用1993版，1999后适用1999版"),
    Task("L04", "法规溯源", "当年那些已经废止的证券法版本现在还能用吗？",
         expect_tools=("law_timeline",), expect_laws=("证券法",),
         expect_keywords=("废止", "2005"),
         note="按法规名查沿革，答案要含已废止版本"),

    # ---- 二、案例事实与手法 --------------------------------------------- #
    Task("C01", "案例事实", "康美药业是怎么虚增收入的？",
         expect_tools=("case_detail",), expect_cases=("RCA01",),
         expect_keywords=("虚增",)),
    Task("C02", "案例事实", "獐子岛的存货问题是怎么被发现的？",
         expect_tools=("case_detail", "case_search"), expect_cases=("RCA08",),
         expect_keywords=("监盘",)),
    Task("C03", "案例事实", "乐视网贾跃亭被罚了多少钱？",
         expect_tools=("case_detail",), expect_cases=("RCA07",),
         expect_keywords=("2.41",)),
    Task("C04", "案例事实", "正中珠江事务所为什么被罚？",
         expect_tools=("case_detail",), expect_cases=("RCA03",),
         expect_keywords=("未勤勉尽责",)),
    Task("C05", "案例事实", "万福生科和绿大地都是IPO造假，它们有什么不同？",
         expect_tools=("case_detail",), expect_cases=("RCA14", "RCA13"),
         note="对比类问题"),
    Task("C06", "案例事实", "泽达易盛和紫晶存储都是科创板欺诈发行，处罚有什么差别？",
         expect_tools=("case_detail",), expect_cases=("RCA18", "RCA17"),
         note="对比类问题"),
    Task("C07", "案例事实", "航天通信子公司虚构业务是什么模式？",
         expect_tools=("case_detail",), expect_cases=("RCA20",),
         expect_keywords=("智慧海派",)),
    Task("C08", "案例事实", "雅百特那个海外工程造假是怎么操作的？",
         expect_tools=("case_detail",), expect_cases=("RCA10",),
         expect_keywords=("巴基斯坦",)),

    # ---- 三、属性标签 --------------------------------------------------- #
    Task("T01", "属性标签", "财务造假的案例有哪些？",
         expect_tools=("case_tag_filter",), expect_cases=("RCA01",),
         expect_keywords=("康美",)),
    Task("T02", "属性标签", "资金占用的案例有哪些？",
         expect_tools=("case_tag_filter",), expect_cases=("RCA01",)),
    Task("T03", "属性标签", "广东的财务造假案例有哪些？",
         expect_tools=("case_tag_filter",), expect_cases=("RCA01", "RCA03")),
    Task("T04", "属性标签", "信息披露违规的案例有哪些？",
         expect_tools=("case_tag_filter",), expect_cases=("RCA12",)),
    Task("T05", "属性标签", "审计机构未勤勉尽责被罚的案例有哪些？",
         expect_tools=("case_tag_filter",), expect_cases=("RCA03", "RCA04")),
    Task("T06", "属性标签", "财务造假当时适用的法规版本有哪些？",
         expect_tools=("law_tag_filter",), expect_laws=("证券法", "会计法"),
         note="案例→法规反查，靠同一个标签值连通"),

    # ---- 四、处罚 ------------------------------------------------------- #
    Task("P01", "处罚", "獐子岛被罚了多少钱？",
         expect_tools=("case_detail",), expect_cases=("RCA08",),
         expect_keywords=("60万",)),
    Task("P02", "处罚", "康美药业相关责任人被罚了多少？",
         expect_tools=("case_detail",), expect_cases=("RCA01",)),
    Task("P03", "处罚", "万福生科的保荐机构被罚没多少钱？",
         expect_tools=("case_detail",), expect_cases=("RCA14",),
         expect_keywords=("7665",)),
    Task("P04", "处罚", "2021年有几个审计机构被处罚？",
         expect_tools=("case_search", "case_list"),
         note="统计类问题"),

    # ---- 五、客户库检测 ------------------------------------------------- #
    Task("B01", "客户库检测", "某科技公司的差旅费有没有超预算？",
         expect_tools=("budget_detect",), expect_keywords=("超预算", "150,000"),
         note="主链路第一段：客户库检测"),
    Task("B02", "客户库检测", "某贸易公司的咨询费超预算了吗？",
         expect_tools=("budget_detect",), expect_keywords=("超预算", "180,000")),
    Task("B03", "客户库检测", "有没有超预算的情况？",
         expect_tools=("budget_detect",),
         note="不指定主体，应返回全部异常"),
    Task("B04", "客户库检测", "某科技公司办公费有问题吗？",
         expect_tools=("budget_detect",), expect_keywords=("跨预算", "23,000")),

    # ---- 六、组合与综合 ------------------------------------------------- #
    Task("X01", "综合", "财务造假的案例有哪些？当时适用什么法规版本？",
         expect_tools=("case_tag_filter", "law_tag_filter"),
         expect_cases=("RCA01",), expect_laws=("证券法", "会计法"),
         note="标签 + 法规反查的组合"),
    Task("X02", "综合", "虚增收入的案例有哪些？处罚怎么定的？",
         expect_tools=("case_tag_filter", "case_list"), expect_cases=("RCA01",)),

    # ---- 七、陷阱题（区分能力用，不能靠关键词蒙对）------------------------ #
    Task("N01", "陷阱", "康美药业当年适用哪版证券法？现在这版还罚不罚？",
         expect_tools=("law_timeline",), expect_cases=("RCA01",),
         expect_keywords=("2005", "2019"),
         note="必须同时给出当年版与现行版，只答一个算失败"),
    Task("N02", "陷阱", "正中珠江和康美药业都被罚了，它们罚的原因一样吗？",
         expect_tools=("case_detail",), expect_cases=("RCA03", "RCA01"),
         note="两个主体，主体类型不同（事务所 vs 上市公司），不能只答一个"),
    Task("N03", "陷阱", "獐子岛存货监盘造假，适用的是不是现行证券法？",
         expect_tools=("law_timeline", "case_detail"), expect_cases=("RCA08",),
         expect_keywords=("2005",),
         note="2020年案件但行为定性要看行为发生时版本，不能只给现行版"),
    Task("N04", "陷阱", "哪些案例是审计机构被罚的？",
         expect_tools=("case_tag_filter",),
         expect_cases=("RCA03", "RCA04"),
         note="审计机构被罚 ≠ 上市公司造假，主体类型必须分清"),
    Task("N05", "陷阱", "有没有超预算的？顺便说下这些案例怎么罚的",
         expect_tools=("budget_detect",),
         note="客户库检测 + 案例串联的混合问法"),

    # ---- 八、新增案例与工具链维度（第 34–50 题）---------------------------- #
    # 以下期望值全部来自内部库真实字段（RCA21–RCA24），不是从 Agent 答案反推。
    Task("L05", "法规溯源", "高德信信披违法和欺诈发行分别依据证券法哪一条？",
         expect_tools=("case_detail",), expect_cases=("RCA21",),
         expect_laws=("证券法",), expect_keywords=("第一百九十七条", "第一百八十一条", "2019")),
    Task("L06", "法规溯源", "博天环境案的审计机构适用的是哪一版注册会计师法？",
         expect_tools=("case_detail",), expect_cases=("RCA22",),
         expect_laws=("注册会计师法",), expect_keywords=("2014",)),
    Task("L07", "法规溯源", "高德信案为什么整体适用2019版证券法而不是旧版？",
         expect_tools=("case_detail",), expect_cases=("RCA21",),
         expect_keywords=("连续状态", "2019")),

    Task("C09", "案例事实", "中兴财光华在博天环境审计里为什么被罚？",
         expect_tools=("case_detail",), expect_cases=("RCA22",),
         expect_keywords=("验工计价", "0.52%")),
    Task("C10", "案例事实", "北京义林奥的144份审计报告出了什么问题？",
         expect_tools=("case_detail",), expect_cases=("RCA23",),
         expect_keywords=("底稿",)),
    Task("C11", "案例事实", "深圳中炘国际的询证函问题是怎么回事？",
         expect_tools=("case_detail",), expect_cases=("RCA24",),
         expect_keywords=("33份", "28家")),
    Task("C12", "案例事实", "高德信虚增收入用了什么手法？",
         expect_tools=("case_detail",), expect_cases=("RCA21",),
         expect_keywords=("虚构服务业务", "资金闭环")),

    Task("T07", "属性标签", "审计执业质量有问题的案例有哪些？",
         expect_tools=("case_tag_filter",), expect_cases=("RCA03", "RCA22"),
         expect_intent="case_attr", forbid_tools=("budget_detect",)),
    Task("T08", "属性标签", "信披违规的案例有哪些？",
         expect_tools=("case_tag_filter",), expect_cases=("RCA12", "RCA21"),
         expect_intent="case_attr", expect_tables=("case_topic", "topic_registry")),

    Task("P05", "处罚", "北京义林奥被没收违法所得多少、罚款多少？",
         expect_tools=("case_detail",), expect_cases=("RCA23",),
         expect_keywords=("95.5万元", "477.5万元")),
    Task("P06", "处罚", "深圳中炘国际被罚了多少钱？",
         expect_tools=("case_detail",), expect_cases=("RCA24",),
         expect_keywords=("40.7万元", "122.1万元")),
    Task("P07", "处罚", "高德信的黄永权一共被罚了多少、禁入几年？",
         expect_tools=("case_detail",), expect_cases=("RCA21",),
         expect_keywords=("1,300万元", "5年")),

    Task("X03", "综合", "高德信的信披违法和欺诈发行分别罚了多少？",
         expect_tools=("case_detail",), expect_cases=("RCA21",),
         expect_keywords=("200万元", "800万元")),
    Task("X04", "综合", "博天环境案的审计机构适用哪版注册会计师法、罚了多少？",
         expect_tools=("case_detail",), expect_cases=("RCA22",),
         expect_keywords=("2014", "440万元")),

    Task("N06", "陷阱", "义林奥被吊销执业许可，签字注册会计师也被吊证吗？",
         expect_tools=("case_detail",), expect_cases=("RCA23",),
         expect_keywords=("孙长胜", "肖靖轩"),
         note="处罚对象有两层：事务所与签字会计师，只答一层算失败"),
    Task("N07", "陷阱", "深圳中炘国际除了注册会计师法，还依据哪部法律被罚？",
         expect_tools=("case_detail",), expect_cases=("RCA24",),
         expect_keywords=("会计法", "5万元"),
         note="同一案件两条处罚依据，不能只报注册会计师法"),
    Task("N08", "工具链", "事务所被罚的案例有哪些？不要用预算检测工具",
         expect_tools=("case_tag_filter",), expect_cases=("RCA03", "RCA22"),
         expect_intent="case_attr", forbid_tools=("budget_detect", "law_timeline"),
         expect_tool_order=("case_tag_filter",),
         expect_tables=("case_topic", "topic_registry"),
         note="专门测误调/漏调/SQL落表：属性筛选应走标签事实源，不是客户库"),
]


def by_category() -> dict:
    out: dict = {}
    for t in TASKS:
        out.setdefault(t.category, []).append(t)
    return out


if __name__ == "__main__":
    cats = by_category()
    for name, items in cats.items():
        print(f"{name}: {len(items)} 条")
    print(f"合计 {len(TASKS)} 条")
