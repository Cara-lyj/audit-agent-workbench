"""法规版本评测统一包（离线优先、唯一口径、四道预算闸）。

模块分层：
    version_rules.py  唯一版本判定口径 + 四层诊断量尺 + 核心指标
    budget.py         唯一预算护栏、成本估算与可插拔后端
    core.py           核心评测入口（27 道检索增强题，现行版诱饵 vs 当年版）
    diagnostic.py     诊断题库生成与单模式评测
    conclusion.py     已落盘回答的结论报告生成（零新增 API 调用）

统一入口：
    python -m evaluation                      # 默认核心离线回放
    python -m evaluation --dry-run            # 零花费预演
    python -m evaluation diagnostic --dry-run # 诊断评测预演
    python -m evaluation conclusion           # 重算结论报告
"""
from evaluation.version_rules import (  # noqa: F401
    CaseData, LayerResult, MIN_CORE_SAMPLES, core_metrics, diagnose_layers,
    equivalent_years, label_years, claim_year, wilson, year_of,
)
from evaluation.budget import (  # noqa: F401
    DryRunBackend, LiveBackend, OfflineBackend, estimate_cost,
)
