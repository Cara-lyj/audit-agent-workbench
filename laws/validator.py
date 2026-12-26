"""校验器：保证法规数据完整、可审计、不会静默出错。

校验规则：
1. 法规 ID 唯一、非空；
2. 生命周期事件日期格式合法，且按日期倒序；
3. 每部法规至少一个节点挂有完整文稿；
4. 完整文稿的每条条文有编号和非空正文；
5. 审计类别在允许的枚举内。
"""
import re
from pathlib import Path
from typing import Iterable, Tuple

from .models import Law
from .registry import EventSpec, LawSpec, REGISTRY, VALID_EVENT_TYPES

VALID_CATEGORIES = {"审计核心", "财政审计", "企业治理", "采购工程", "财税合规", "内部控制", "资本市场", "审计相关"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ARTICLE_RE = re.compile(r"^第([一二三四五六七八九十百千零〇]+)条$")
CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNITS = {"十": 10, "百": 100, "千": 1000}


class ValidationError(ValueError):
    pass


def cn_to_int(text: str) -> int:
    """把中文数字（用于条号）转为整数，支持到「九百九十九条」。"""
    total = 0
    section = 0
    digit = 0
    for char in text:
        if char in CN_DIGITS:
            digit = CN_DIGITS[char]
        elif char in CN_UNITS:
            unit = CN_UNITS[char]
            section += (digit or 1) * unit
            digit = 0
        else:
            raise ValidationError(f"非法中文数字: {text!r}")
    return section + digit


def validate_laws(laws: Iterable[Law]) -> None:
    laws = list(laws)
    seen = set()
    for law in laws:
        if not law.id or law.id in seen:
            raise ValidationError(f"法规 ID 缺失或重复: {law.id!r}")
        seen.add(law.id)
        if law.category not in VALID_CATEGORIES:
            raise ValidationError(f"{law.id} 类别非法: {law.category!r}")
        if not law.events:
            raise ValidationError(f"{law.id} 无生命周期事件")

        dates = []
        full_text_count = 0
        for ev in law.events:
            if not DATE_RE.match(ev.date):
                raise ValidationError(f"{law.id} 事件日期格式错误: {ev.date!r}")
            dates.append(ev.date)
            if ev.full_text is not None:
                full_text_count += 1
                _validate_full_text(law.id, ev.date, ev.full_text)
        if dates != sorted(dates, reverse=True):
            raise ValidationError(f"{law.id} 生命周期未按时间倒序: {dates}")
        if full_text_count == 0:
            raise ValidationError(f"{law.id} 没有任何完整文稿版本")


def validate_registry(raw_dir: Path, specs: Iterable[LawSpec] = REGISTRY) -> Tuple[LawSpec, ...]:
    """校验源码登记处：类别、类型、事件顺序、原文文件存在。"""
    specs = tuple(specs)
    ids = set()
    for spec in specs:
        if not spec.id or spec.id in ids:
            raise ValidationError(f"法规 ID 缺失或重复: {spec.id!r}")
        ids.add(spec.id)
        if spec.category not in VALID_CATEGORIES:
            raise ValidationError(f"{spec.id} 审计类别非法: {spec.category!r}")
        if not spec.events:
            raise ValidationError(f"{spec.id} 无生命周期事件")
        dates = tuple(ev.date for ev in spec.events)
        if dates != tuple(sorted(dates, reverse=True)):
            raise ValidationError(f"{spec.id} 事件未按时间倒序: {dates}")
        if not any(ev.source for ev in spec.events):
            raise ValidationError(f"{spec.id} 没有任何事件挂接完整原文")
        for ev in spec.events:
            _validate_event_spec(spec.id, ev, raw_dir)
    return specs


def _validate_event_spec(law_id: str, ev: EventSpec, raw_dir: Path) -> None:
    if not DATE_RE.match(ev.date):
        raise ValidationError(f"{law_id} 事件日期格式错误: {ev.date!r}")
    if ev.event_type not in VALID_EVENT_TYPES:
        raise ValidationError(f"{law_id} 事件类型非法: {ev.event_type!r}")
    if not ev.label.strip() or not ev.summary.strip():
        raise ValidationError(f"{law_id}/{ev.date} 事件标题或说明为空")
    if ev.source:
        path = raw_dir / ev.source
        if not path.is_file():
            raise ValidationError(f"{law_id}/{ev.date} 原文文件不存在: {path}")
        if not path.read_text(encoding="utf-8").strip():
            raise ValidationError(f"{law_id}/{ev.date} 原文文件为空: {path}")


def _validate_full_text(law_id: str, date: str, ft) -> None:
    if not ft.chapters:
        raise ValidationError(f"{law_id}/{date} 文稿无章节")
    total = 0
    expected = 1
    for ch in ft.chapters:
        if not ch.title.strip():
            raise ValidationError(f"{law_id}/{date} 存在空章节标题")
        if not ch.articles:
            raise ValidationError(f"{law_id}/{date} 章节 {ch.title!r} 无条文")
        for art in ch.articles:
            if not art.no.strip() or not art.text.strip():
                raise ValidationError(f"{law_id}/{date} 存在空的条号或条文")
            m = ARTICLE_RE.match(art.no.strip())
            if not m:
                raise ValidationError(f"{law_id}/{date} 条号格式异常: {art.no!r}")
            actual = cn_to_int(m.group(1))
            if actual != expected:
                raise ValidationError(
                    f"{law_id}/{date} 条文不连续: 期望第{expected}条，实际{art.no}"
                )
            expected += 1
            total += 1
    if total < 5:
        raise ValidationError(f"{law_id}/{date} 条文数异常偏少: {total}")
