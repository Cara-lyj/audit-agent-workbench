"""外部公开案例检索（审计署官网）与当年/现行法规对照。

边界：
  1. 外部案例**不入库**，只做实时检索 + 展示 + 官方原文链接溯源；
  2. 实时检索优先抓审计署官网 HTML 页面；若官方 WAF/网络临时不可用，
     降级到已核验的公开摘录并如实标注来源模式，绝不伪造案例；
  3. 每条外部案例按其发生/公告年份，调用 internal 库的 statute_contrast
     给出「当年有效法规」vs「现行有效法规」对照，与公司问题使用同一套规则。
"""
from __future__ import annotations

import html
import re
import urllib.request
from typing import Any, Dict, List, Optional, Sequence

from db.config import connect
from .review import statute_contrast

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
      "Accept-Language": "zh-CN,zh;q=0.9"}

# 实时检索入口：审计署官网公开 HTML 页面（公告列表 + 审计工作报告 / 整改报告）
_LIVE_PAGES = [
    ("https://www.audit.gov.cn/n5/n25/index.html", "审计署公告及解读", 2026),
    ("https://www.audit.gov.cn/n4/n19/c123683/content.html",
     "国务院关于2017年度中央预算执行和其他财政收支的审计工作报告", 2018),
    ("https://www.audit.gov.cn/n4/n19/c142825/content.html",
     "国务院关于2019年度中央预算执行和其他财政收支审计查出问题整改情况的报告", 2020),
]

_TYPE_KEYWORDS: Dict[str, Sequence[str]] = {
    "超预算使用": ("超预算", "超范围列支", "超标准支出", "扩大...支出范围"),
    "无预算支出": ("无预算", "未纳入预算", "未按规定...预算"),
    "跨科目列支": ("超范围列支", "直接列支费用", "未按规定计入", "科目"),
    "重复报销": ("重复支付", "重复申报", "重复报销", "报销审核", "超范围报销"),
}
_DEFAULT_KEYWORDS: Sequence[str] = ("预算", "列支", "报销", "重复")

# 经联网核验的审计署官方公开案例摘录（来自 audit.gov.cn 公告/报告原文，不入库）
_VERIFIED: List[Dict[str, Any]] = [
    {
        "issue_type": "超预算使用",
        "year": 2017,
        "title": "国务院关于2017年度中央预算执行和其他财政收支的审计工作报告",
        "published": "2018-06-20",
        "unit": "12个部门和12家所属单位",
        "quote": "会议和培训管理方面，12个部门和12家所属单位超预算、超标准、超范围列支，或转由其他单位承担会议费、培训费2808.91万元。",
        "url": "https://www.audit.gov.cn/n4/n19/c123683/content.html",
    },
    {
        "issue_type": "超预算使用",
        "year": 2022,
        "title": "2024年第1号公告：中央部门单位2023年预算执行等情况审计结果",
        "published": "2024-06-25",
        "unit": "所属宁波、南京2个海关",
        "quote": "2022年，所属宁波、南京2个海关无预算、超预算列支三公经费等28.59万元。",
        "url": "https://www.audit.gov.cn/n5/n25/c10423754/content.html",
    },
    {
        "issue_type": "无预算支出",
        "year": 2022,
        "title": "2024年第1号公告：中央部门单位2023年预算执行等情况审计结果",
        "published": "2024-06-25",
        "unit": "会本级",
        "quote": "2022年，会本级无预算动用结存资金安排支出，涉及金额1013.45万元。",
        "url": "https://www.audit.gov.cn/n5/n25/c10423754/content.html",
    },
    {
        "issue_type": "无预算支出",
        "year": 2017,
        "title": "国务院关于2017年度中央预算执行和其他财政收支的审计工作报告",
        "published": "2018-06-20",
        "unit": "4个部门和10家所属单位",
        "quote": "4个部门和10家所属单位无预算、超预算列支或转由其他单位承担出国(境)费用852.86万元。",
        "url": "https://www.audit.gov.cn/n4/n19/c123683/content.html",
    },
    {
        "issue_type": "跨科目列支",
        "year": 2020,
        "title": "2024年第1号公告：中央部门单位2023年预算执行等情况审计结果",
        "published": "2024-06-25",
        "unit": "所属广州、上海、青岛等8个海关",
        "quote": "2020年5月至2023年6月，所属广州、上海、青岛等8个海关超范围列支项目经费2094.68万元，其中2023年8.43万元。",
        "url": "https://www.audit.gov.cn/n5/n25/c10423754/content.html",
    },
    {
        "issue_type": "跨科目列支",
        "year": 2021,
        "title": "2025年第1号公告：中央部门单位2024年度预算执行等情况审计结果",
        "published": "2025-06-24",
        "unit": "所本级",
        "quote": "2021年至2024年8月，所本级部分基建支出直接列支费用，未按规定计入“固定资产”或“长期待摊费用”等科目，涉及金额8411.5万元。",
        "url": "https://www.audit.gov.cn/n5/n25/c10620150/content.html",
    },
    {
        "issue_type": "重复报销",
        "year": 2025,
        "title": "2026年第1号公告：中央部门单位2025年度预算执行等情况审计结果",
        "published": "2026-06-23",
        "unit": "所属信息中心",
        "quote": "所属信息中心重复支付1个信息系统数据采集费用28.68万元；部本级和所属信息中心重复申报科技部门户网站建设运维资金70万元。",
        "url": "https://www.audit.gov.cn/n5/n25/c10792969/content.html",
    },
    {
        "issue_type": "重复报销",
        "year": 2025,
        "title": "2026年第1号公告：中央部门单位2025年度预算执行等情况审计结果",
        "published": "2026-06-23",
        "unit": "所属四川省分行",
        "quote": "所属四川省分行医疗补助报销审核把关不严，存在超范围报销诊疗项目和非医疗收费专用发票问题，涉及金额260.69万元。",
        "url": "https://www.audit.gov.cn/n5/n25/c10792969/content.html",
    },
    {
        "issue_type": "重复报销",
        "year": 2013,
        "title": "2025年第1号公告：中央部门单位2024年度预算执行等情况审计结果",
        "published": "2025-06-24",
        "unit": "所属服务中心下属1家企业",
        "quote": "2013年至2024年，所属服务中心下属1家企业招待费报销未按规定附接待清单和公函，涉及金额71.36万元，其中2024年2519元。",
        "url": "https://www.audit.gov.cn/n5/n25/c10620150/content.html",
    },
]


def _clean(s: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _fetch(url: str, timeout: float = 2.5) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def live_probe(keywords: Sequence[str]) -> Dict[str, Any]:
    """实时探测审计署官网，返回命中的原文片段与状态。"""
    hits: List[Dict[str, Any]] = []
    errors: List[str] = []
    for url, title, year in _LIVE_PAGES:
        try:
            text = _clean(_fetch(url))
        except Exception as exc:  # noqa: BLE001 - 外网波动如实记录，不伪造
            errors.append(f"{title}: {type(exc).__name__}")
            continue
        for kw in keywords:
            if kw in text:
                pos = text.find(kw)
                quote = text[max(0, pos - 70): pos + 140]
                hits.append({"title": title, "year": year, "quote": quote,
                             "url": url, "published": "", "unit": "审计署公开报告",
                             "matched_keyword": kw})
                break
    return {"ok": bool(hits), "hits": hits, "errors": errors}


def external_review(issue_type: str, live: bool = True,
                    probe: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按问题类型返回审计署同类案例，并为每条附当年/现行法规对照。

    probe 可由调用方共享一次实时探测结果，避免多类问题重复访问官网。
    """
    kws = list(_TYPE_KEYWORDS.get(issue_type, _DEFAULT_KEYWORDS))
    if probe is not None:
        active_probe = probe
    elif live:
        active_probe = live_probe(kws)
    else:
        active_probe = {"ok": False, "hits": [], "errors": []}
    probe = active_probe
    cases: List[Dict[str, Any]] = []

    verified = [c for c in _VERIFIED
                if c["issue_type"] == issue_type or
                any(k.strip("...") in c["quote"] for k in kws)]
    live_hits = [h for h in probe.get("hits", [])
                 if any(k.strip("...") in (h.get("matched_keyword", "") + h.get("quote", ""))
                        for k in kws)]
    # 去重后优先展示实时命中的官方页面，再补充已核验的具体问题摘录
    seen_urls = set()
    for c in live_hits[:2] + verified[:3]:
        key = (c["title"], c["quote"][:40])
        if key in seen_urls:
            continue
        seen_urls.add(key)
        internal = connect("internal", readonly=True)
        try:
            statutes = statute_contrast(internal, f"{c.get('year') or 2024}-06-01", issue_type)
        finally:
            internal.close()
        cases.append({
            **c,
            "source": "审计署官网",
            "source_mode": "实时检索" if c in live_hits else "已核验公开摘录",
            "statutes": statutes,
        })
    return {
        "issue_type": issue_type,
        "keywords": kws,
        "source": "审计署官网（外部公开案例，不入库）",
        "live_ok": probe["ok"],
        "live_errors": probe["errors"],
        "cases": cases,
        "note": ("外部案例来自审计署官网公开公告/报告，不写入本地案例库；"
                 "当年/现行法规按案例发生年份与内部库真实法规生效日期匹配。"),
    }
