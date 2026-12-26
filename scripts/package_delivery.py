"""打包选题三「可运行全量代码」交付包。

用法：
    python scripts/package_delivery.py

产物：
    experiments/results/审计场景法规版本感知类案检索智能体_全量代码.zip

包含完整源码、测试、评测脚本、UML、依赖声明、双库数据、评测原始结果与运行日志；
仅排除本地 API 凭据（.env）与编辑器/解释器缓存。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "experiments" / "results" / "审计场景法规版本感知类案检索智能体_全量代码.zip"

EXCLUDE_DIRS = {
    ".workbuddy", ".vscode", ".git", "__pycache__",
    "audit_workbench.egg-info", ".pytest_cache",
}
EXCLUDE_FILES = {".env"}
EXCLUDE_SUFFIX = (".pyc", ".pyo", ".tmp", ".bak", ".zip")

README_TXT = """内审工作台 · 选题三「小型智能体系统」全量代码交付包
=====================================================

对应报告：《审计场景法规版本感知类案检索智能体_期末实验报告.docx》

一、包内内容
- agent/         LangGraph 状态机（21 字段 AuditState、7 节点、2 组条件边）、10 个只读工具、
                 SQL 预览/修复/复核闭环、LLM 客户端、主体隔离往期案例匹配
- cases/         案例库构建、FTS5 与版本展开检索、24 条公开判例 + 12 条私有案例种子
- laws/          法规版本链、条文解析与生成、生效时点判定
- client/        客户库建库、纯标准库 Excel 读写、四表主体隔离、固定种子测试数据
- db/            双库连接配置、方言适配、审计日志（含已构建的 audit_internal.db / audit_client.db）
- evaluation/    24 题 × 4 臂消融、检索/端到端/生成评估、版本对照实验、预算闸、查重自查
- web/           本地工作台 HTTP 服务与前端
- scripts/       一键校验、评分对账、建库与建站、UML 渲染、Word 生成、服务启动、本打包脚本
- tests/         461 项单元测试
- docs/uml/      类图 / 时序图 / 状态图（SVG + PNG）
- data/          运行日志 audit_trail.jsonl（含真实 SQL、trace_id、耗时）
- experiments/results/  四臂消融、检索、端到端、生成、版本对照等全部原始 JSON / MD 产物
- README.md / pyproject.toml / requirements.txt / .env.example

二、排除项（安全与整洁）
- .env：本地 API 凭据，绝不随包交付；如需复现真实模型路径，按 .env.example 自行填写
- 编辑器与解释器缓存（__pycache__、.pytest_cache、.workbuddy 等）

三、快速复现（Python 3.10）
    conda create -n audit python=3.10 -y
    conda activate audit
    python -m pip install -e ".[agent]"
    python scripts/verify_all.py            # 法规源码校验 + 461 项测试 + DOM 冒烟
    python scripts/audit_rubric.py          # 评分标准逐条对账
    python evaluation/agent_bench.py        # 规则路径四臂消融（0 次网络请求）
    python scripts/serve.py --port 8765     # 启动本地工作台

随机种子：evaluation/agent_bench.py 的 SEED = 20261225。
"""


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if p.name in EXCLUDE_FILES or p.name.endswith(EXCLUDE_SUFFIX):
            continue
        files.append(p)

    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("内审工作台/交付说明.txt", README_TXT)
        for p in files:
            rel = p.relative_to(ROOT).as_posix()
            z.write(p, f"内审工作台/{rel}")

    py = [p for p in files if p.suffix == ".py"]
    print(f"已生成：{OUT}")
    print(f"文件数 {len(files) + 1}（其中 .py {len(py)} 个）")
    print(f"体积 {OUT.stat().st_size / 1024 / 1024:.2f} MB")
    print("已排除：.env、缓存与编辑器目录")


if __name__ == "__main__":
    main()
