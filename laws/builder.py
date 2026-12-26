"""构建器：从登记处 + 独立原文文件生成校验后的法规数据和工作台页面。

构建产物（data/generated、web/static/workbench.html）属于可再生的中间结果，不应当手工修改；
唯一事实源是 laws/registry.py 与 data/laws_raw/*.md。
"""
import json
from pathlib import Path
from typing import Iterable, List

from .models import Law, LifeEvent
from .registry import LawSpec, REGISTRY
from .text_parser import parse_full_text
from .validator import validate_laws, validate_registry

# 路径均相对项目根：代码在 laws/，数据与构建资产分别放在 data/ 与 legacy/。
DATA_PATH = Path("data/generated/laws.json")
REPORT_PATH = Path("data/generated/build_report.json")
TEMPLATE_PATH = Path("web/source/workbench.template.html")
DIST_PATH = Path("web/static/workbench.html")
PLACEHOLDER = "__LAWS_DATA__"
FIRM_STORE_PLACEHOLDER = "__FIRM_STORE_JS__"
FIRM_STORE_PATH = Path("web/source/case_store.js")


def _iso_date(text: str) -> str:
    """把「2020年3月1日」这类中文日期转成 ISO；无法解析则返回空串。"""
    import re
    m = re.search(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日",
                  str(text or ""))
    if not m:
        return ""
    return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def build_laws(root: Path, specs: Iterable[LawSpec] = REGISTRY) -> List[Law]:
    """读取登记处与原文文件，返回经过完整校验的 Law 列表。"""
    root = Path(root)
    specs = validate_registry(root / "data" / "laws_raw", specs)
    laws: List[Law] = []
    for spec in specs:
        events: List[LifeEvent] = []
        for ev in spec.events:
            full_text = None
            if ev.source:
                raw = (root / "data" / "laws_raw" / ev.source).read_text(encoding="utf-8")
                full_text, _ = parse_full_text(
                    raw=raw,
                    title=spec.name,
                    promulgation=ev.promulgation,
                    effective=ev.effective,
                    source=ev.doc_source,
                )
            events.append(LifeEvent(
                date=ev.date,
                type=ev.event_type,
                label=ev.label,
                summary=ev.summary,
                full_text=full_text,
                effective=_iso_date(ev.effective),
            ))
        laws.append(Law(
            id=spec.id,
            name=spec.name,
            short=spec.short,
            category=spec.category,
            issue=spec.issue,
            purpose=spec.purpose,
            latest=spec.latest,
            events=events,
        ))
    validate_laws(laws)
    return laws


def build_report(laws: Iterable[Law]) -> dict:
    """生成构建统计，便于测试与人工核对。"""
    laws = list(laws)
    return {
        "laws": len(laws),
        "categories": sorted({law.category for law in laws}),
        "versions": sum(1 for law in laws for ev in law.events if ev.full_text),
        "events": sum(len(law.events) for law in laws),
        "articles": sum(
            len(ch.articles)
            for law in laws
            for ev in law.events
            if ev.full_text
            for ch in ev.full_text.chapters
        ),
        "detail": [
            {
                "id": law.id,
                "name": law.name,
                "category": law.category,
                "events": len(law.events),
                "full_versions": [ev.date for ev in law.events if ev.full_text],
                "articles": sum(
                    len(ch.articles)
                    for ev in law.events
                    if ev.full_text
                    for ch in ev.full_text.chapters
                ),
            }
            for law in laws
        ],
    }


def _safe_json(payload: object) -> str:
    """避免原文中出现 </script> 时提前闭合页面脚本节点。"""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def write_outputs(root: Path, laws: Iterable[Law]) -> dict:
    """写出生成数据、构建报告与最终工作台页面。"""
    root = Path(root)
    laws = list(laws)
    payload = [law.to_dict() for law in laws]
    report = build_report(laws)

    data_path = root / DATA_PATH
    data_path.parent.mkdir(parents=True, exist_ok=True)
    data_path.write_text(_safe_json(payload) + "\n", encoding="utf-8")

    report_path = root / REPORT_PATH
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    template = (root / TEMPLATE_PATH).read_text(encoding="utf-8")
    if template.count(PLACEHOLDER) != 1:
        raise ValueError(f"模板占位符数量异常: {template.count(PLACEHOLDER)}")
    html = template.replace(PLACEHOLDER, _safe_json(payload))

    # 往期案例库页面由 case_store.js 提供（模板中的占位符已并入 __FIRM_STORE_JS__，
    # 名称沿用历史以兼容既有模板）。
    firm_js_path = root / FIRM_STORE_PATH
    if html.count(FIRM_STORE_PLACEHOLDER) == 1:
        if firm_js_path.exists():
            firm_js = firm_js_path.read_text(encoding="utf-8")
            html = html.replace(FIRM_STORE_PLACEHOLDER, firm_js)
        else:
            html = html.replace(FIRM_STORE_PLACEHOLDER, "")

    dist_path = root / DIST_PATH
    dist_path.parent.mkdir(parents=True, exist_ok=True)
    dist_path.write_text(html, encoding="utf-8")
    return report
