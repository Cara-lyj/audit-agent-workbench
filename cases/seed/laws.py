"""法规种子兼容层：法规层已改为以 laws/ 为唯一事实源。

历史结构（案例自带法规登记 + 手写法条正文 + 法规库映射表）已下线：
- 法规登记、版本节点、章节、法条原文 → 由 laws/db_seed.py 从
  laws/registry.py + data/laws_raw/*.md 生成，不再在案例种子中重复维护；
- 案例侧只保留「这个案例当年适用哪一版法规」这层事实，
  即 SeedViolation.applied_version_id / current_version_id，
  它们指向 law_version.id（L09@2006-01-01 这类）。

保留本文件仅为让 cases.seed 的导入路径稳定。
"""

from __future__ import annotations

from .common import SeedBundle

__all__ = ["load"]


def load() -> SeedBundle:
    """法规层不再由案例种子提供，返回空包。"""
    return SeedBundle()
