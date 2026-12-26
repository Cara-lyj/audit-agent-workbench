"""审计案例种子数据模块集合（按数据类型分类）。

    common.py       公共数据结构类型
    cases.py        案例（24 个）、主题关联、规则维度字段与流水派生入口
    article_refs.py 条号引用解析（把决定书里的条号串展开成结构化引用）
    laws.py         法规层兼容壳：法规事实源已迁到 laws/（registry + raw/*.md）
    sources.py      溯源文书（文本层）
    tags.py         属性标签词表与标注（仅案件性质/地区两个语义维度）
    transactions.py 案例流水明细派生（从 metrics 生成示例凭证）
"""

from .common import (
    SeedBundle,
    SeedCase,
    SeedEvidence,
    SeedMetric,
    SeedSanction,
    SeedSource,
    SeedTransaction,
    SeedViolation,
    SeedViolationArticle,
)
from . import article_refs, cases, laws, sources, tags, transactions

__all__ = [
    "SeedBundle", "SeedCase", "SeedEvidence", "SeedMetric",
    "SeedSanction", "SeedSource", "SeedTransaction",
    "SeedViolation", "SeedViolationArticle",
    "article_refs", "cases", "laws", "sources", "tags", "transactions",
]
