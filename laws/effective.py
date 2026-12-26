"""法规版本的生效链：按「生效日」排序，而不是「通过日」。

★ 为什么必须按生效日排：
    版本节点的 date 是**通过/公布**日，不等于**生效**日。
    《证券法》2013 年第二次修正 2013-06-29 通过，但其对证券法的修改
    随 2014-08-31 第三次修正决定一并施行；2014 年第三次修正决定原文
    「本决定自公布之日起施行」—— 两者生效日同为 2014-08-31。
    只按通过日排，会把生效链排成 "2013-06-29 → 2014-08-31"，
    从而把 2015–2019 年案发行为误判为适用 2005 年修订版
    （本次修正即因此把 19 条证券法案例的适用版本定成了旧版）。

判断"某行为当时应适用哪一版"必须按生效日排序，并且用**行为终了时点**
去匹配（持续性违法行为的定性以行为终了时有效的法律为准）。

本模块是唯一事实源 laws/registry.py 的派生视图，db_seed 与案例种子共用，
避免两处各算一套生效链而互相漂移。
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Tuple

from .registry import EventSpec

_ISO_RE = re.compile(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_ISO_ALREADY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _iso(text: str) -> str:
    """把日期归一成 ISO：已是 ISO 的原样返回，中文日期「2020年3月1日」转换。

    必须同时接受两种形态：registry 里写的是中文日期，而 builder 产出的
    LifeEvent.effective 已经是 ISO —— 只认中文会让后者被解析成空串，
    修正节点的生效日就会整个丢掉（证券法 2014 年第三次修正版就是这么丢的）。
    """
    t = str(text or "").strip()
    if _ISO_ALREADY.match(t):
        return t
    m = _ISO_RE.search(t)
    if not m:
        return ""
    return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def node_effective(ev) -> str:
    """单个版本节点的生效日 ISO；无法确定则空串。

    规则（与 laws/db_seed.py 的落库口径一致）：
      1. registry 显式声明了 effective → 用它（修正/修订节点靠这条落生效日）；
      2. type 为「施行」或该节点收录了全文 → 用通过日（历史上这两类节点
         的通过日即生效日）。

    同时接受 registry 的 EventSpec（字段名 event_type）与
    builder 产出的 LifeEvent（字段名 type）。
    """
    eff = _iso(getattr(ev, "effective", "") or "")
    if eff:
        return eff
    ev_type = getattr(ev, "event_type", "") or getattr(ev, "type", "")
    if ev_type == "施行" or getattr(ev, "source", None):
        return getattr(ev, "date", "")
    return ""


def version_chain(specs: Iterable) -> Dict[str, List[Tuple[str, str]]]:
    """law_id → [(version_id, effective_on)]，只含已生效节点，按生效日排序。

    同日生效的多个节点按 version_id 排序：修正节点（如 2014 年第三次修正）
    的 ID 日期晚于被其修正的通过节点（2013 年第二次修正），故排在前者 ——
    当日有效的文本是最后一次修正后的文本。
    """
    out: Dict[str, List[Tuple[str, str]]] = {}
    for spec in specs:
        items: List[Tuple[str, str]] = []
        for ev in spec.events:
            eff = node_effective(ev)
            if not eff:
                continue
            items.append((f"{spec.id}@{ev.date}", eff))
        items.sort(key=lambda x: (x[1], x[0]))
        out[spec.id] = items
    return out


def resolve_version(chain: Dict[str, List[Tuple[str, str]]],
                    law_id: str, on_date: str) -> str:
    """某日期当日有效的版本 ID；找不到返回空串。"""
    if not on_date:
        return ""
    cands = [vid for vid, eff in chain.get(law_id, []) if eff <= on_date]
    return cands[-1] if cands else ""


def resolve_by_year(chain: Dict[str, List[Tuple[str, str]]],
                    law_id: str, year: int) -> str:
    """某年年末时点有效的版本 ID（持续性行为取行为终了年）。"""
    if not year:
        return ""
    return resolve_version(chain, law_id, "%04d-12-31" % year)


def version_intervals(chain: Dict[str, List[Tuple[str, str]]]) -> Dict[str, Tuple[str, str]]:
    """version_id → (生效起, 生效止)。生效止 = 下一生效版本的生效日；最后一版为无穷远。

    用来判断"人工标注的适用版本，在该案行为期内是否曾经有效"。
    """
    out: Dict[str, Tuple[str, str]] = {}
    for law_id, items in chain.items():
        for i, (vid, eff) in enumerate(items):
            end = items[i + 1][1] if i + 1 < len(items) else "9999-12-31"
            out[vid] = (eff, end)
    return out


def overlaps(version_id: str, intervals: Dict[str, Tuple[str, str]],
             start: str, end: str) -> bool:
    """该版本的有效区间是否与 [start, end] 有交集。"""
    iv = intervals.get(version_id)
    if not iv:
        return False
    return iv[0] <= end and iv[1] > start


_YEAR_RE = re.compile(r"((?:19|20)\d{2})")

# 开放上界：行为延续到文本未给出的更晚时点（上市后 / 至今 / 其后…）
# 注意不要匹配「2019年以后」这种**年份已给出**的表述 —— 那种情况上界就是该年份。
_OPEN_END_RE = re.compile(
    r"(?:及|、|，|,)?\s*(?:上市后|上市以后|发行后|注册后|挂牌后)"
    r"|至今|其后|延续至|持续至")


def period_years(period: str) -> Tuple[Optional[int], Optional[int]]:
    """案发期间的起止年份（取期间里出现的最早/最晚年份）。

    取最大年份：持续性违法（如「2007 至 2016」）以行为终了时有效的法律为准。
    期间里出现的所有年份都属于案情时间范围，不会混入无关年份。

    **开放上界**：期间文本形如「2016 至 2019上半年**及上市后**」时，行为延续到
    上市之后（紫晶存储 2021-01 上市，上市后信披违法发生在 2020-03-01 之后），
    但文本里没有更晚的年份。此时上界不能停在 2019 —— 否则适用版本会被误判为
    「行为期外」而错标成行为早期版本。此类期间返回上界 None，表示
    「行为延续至处罚时点」，由调用方按处罚/决定年份兜底。
    """
    years = [int(m.group(1)) for m in _YEAR_RE.finditer(period or "")]
    if not years:
        return None, None
    lo, hi = min(years), max(years)
    # 「及上市后」「上市后」「至今」「其后」等开放表述 → 上界未知
    if _OPEN_END_RE.search(period or ""):
        return lo, None
    return lo, hi


def period_end_year(period: str) -> Optional[int]:
    """从案发期间文本取**行为终了年**。"""
    return period_years(period)[1]
