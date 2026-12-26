"""内审工作台法规库：模块化源码包。

对外导出模型、登记处、解析器与校验器。
"""
from .builder import build_laws, build_report, write_outputs
from .models import Article, Chapter, FullText, LifeEvent, Law
from .registry import EventSpec, LawSpec, REGISTRY, VALID_EVENT_TYPES
from .text_parser import parse_full_text
from .validator import (
    ValidationError,
    cn_to_int,
    validate_laws,
    validate_registry,
)

__all__ = [
    "build_laws",
    "build_report",
    "write_outputs",
    "Article",
    "Chapter",
    "FullText",
    "LifeEvent",
    "Law",
    "EventSpec",
    "LawSpec",
    "REGISTRY",
    "VALID_EVENT_TYPES",
    "parse_full_text",
    "ValidationError",
    "cn_to_int",
    "validate_laws",
    "validate_registry",
]
