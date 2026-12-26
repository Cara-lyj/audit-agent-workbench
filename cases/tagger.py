"""LLM 属性标签打标流水线（受控词表约束）。

链路：案情文本 -> prompt（显式给出该维度全部合法 ID） -> LLM 输出 JSON
      -> 词表硬校验 -> 内存提案 -> 与 gold 评测 -> 达标后才写入 entity_tag。

硬约束：词表从 tag_value 单表读；越界 ID 丢弃；gold（source != 'llm_api'）
全程只读，模型产出先进内存提案，评测达标才以「只增不删」写入标注表。
不再建提案表（原 case_tag_proposal 是 0 行空表，无实际价值）。

真实模型通过环境变量接入，未配置时可用 ScriptedLLM 离线跑通全链路：
  AUDIT_LLM_BASE_URL  默认 https://api.openai.com/v1
  AUDIT_LLM_API_KEY   未设置即视为离线模式
  AUDIT_LLM_MODEL     默认 gpt-4o-mini
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from db.config import db_path as _db_path  # noqa: E402

DB_PATH = _db_path("internal")
PROMPT_VERSION = "tag-v2-codebook"

# 交给模型做语义映射的维度。其余维度（金额/处罚/年代/主体）由结构化字段直接算，
# 规则零成本、可复现，不需要调模型。
MODEL_DIMENSIONS: Tuple[str, ...] = ("case_nature", "region")
GOLD_SOURCES: Tuple[str, ...] = ("llm_from_db", "llm_inferred")


# --------------------------------------------------------------------------- #
# 受控词表
# --------------------------------------------------------------------------- #
def load_vocab(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    """从 tag_value 单表里读维度与合法取值，作为模型唯一可选空间。"""
    conn.row_factory = sqlite3.Row
    dims: Dict[str, Dict[str, Any]] = {}
    for r in conn.execute(
            "SELECT dimension AS id, dimension_name AS name, dimension_definition AS definition,"
            "MAX(multi_value) AS multi_value, MAX(source_kind) AS source_kind "
            "FROM tag_value GROUP BY dimension, dimension_name, dimension_definition"):
        dims[r["id"]] = {"name": r["name"], "definition": r["definition"],
                         "multi_value": bool(r["multi_value"]),
                         "source_kind": r["source_kind"], "values": []}
    for r in conn.execute(
            "SELECT id,dimension,value,definition FROM tag_value ORDER BY dimension,sort_no"):
        if r["dimension"] in dims:
            dims[r["dimension"]]["values"].append(
                {"id": r["id"], "value": r["value"], "definition": r["definition"]})
    if not dims:
        raise RuntimeError("受控词表为空：请先运行 python scripts/build_db.py")
    return dims


def load_codebook(dimension: str) -> str:
    """从 docs/标注准则.md 取该维度的判题标准（标记段落内原文）。

    准则与代码分离：改准则只改文档，重跑评测即生效。
    """
    path = Path(__file__).resolve().parents[1] / "docs" / "标注准则.md"
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8")
    start = f"<!-- CODEBOOK:{dimension} -->"
    end = f"<!-- /CODEBOOK:{dimension} -->"
    if start not in text or end not in text:
        return ""
    return text.split(start, 1)[1].split(end, 1)[0].strip()


def build_prompt(case: sqlite3.Row, dimension: str, vocab: Dict[str, Dict[str, Any]],
                 violations: Sequence[str] = (), codebook: str | None = None) -> str:
    """构造标注 prompt：把词表钉死在上下文里，只要求返回 ID 数组。"""
    d = vocab[dimension]
    lines = [
        "你是审计案例属性标注员。只能从下面『合法取值』中选择标签 ID，禁止自造标签。",
        f"标注维度：{d['name']}（{d['definition']}）",
        f"该维度{'可多选' if d['multi_value'] else '只能选 1 个'}。",
        "合法取值（ID | 名称 | 含义）：",
    ]
    lines += [f"- {v['id']} | {v['value']} | {v['definition']}" for v in d["values"]]
    rules = load_codebook(dimension) if codebook is None else codebook
    if rules:
        lines += ["", "标注准则（判题标准，优先于上面的简短定义；文档没提到的按词表定义）：", rules]
    lines += ["", "案例事实：",
              f"标题：{case['title']}",
              f"当事人：{case['party']}",
              f"案情摘要：{case['case_summary']}",
              f"主要手法：{case['scheme'] or '（无）'}"]
    if violations:
        lines.append("违规定性：" + "；".join(violations))
    lines += ["", '只输出 JSON，格式：{"value_ids":["ID1","ID2"],"basis":"简要依据"}',
              "不要输出任何其它文字。"]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 模型客户端（可插拔）
# --------------------------------------------------------------------------- #
class NoCredentials(RuntimeError):
    """未配置 API key：评测脚本据此自动切换离线模式。"""


class LLMClient:
    name = "base"

    def complete(self, prompt: str, case_id: str = "", dimension: str = "") -> str:
        raise NotImplementedError


class OpenAICompatibleLLM(LLMClient):
    """OpenAI 兼容 /chat/completions；只依赖标准库，不引入第三方包。"""

    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 model: str | None = None, timeout: int = 30) -> None:
        self.base_url = (base_url or os.environ.get("AUDIT_LLM_BASE_URL")
                         or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key or os.environ.get("AUDIT_LLM_API_KEY", "")
        self.model = model or os.environ.get("AUDIT_LLM_MODEL") or "gpt-4o-mini"
        self.timeout = timeout
        if not self.api_key:
            raise NoCredentials("未设置 AUDIT_LLM_API_KEY，切到离线模式")
        self.name = self.model

    def complete(self, prompt: str, case_id: str = "", dimension: str = "") -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": "你是审计案例属性标注员，只输出 JSON。"},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}",
                     "Content-Type": "application/json"})
        last: Exception | None = None
        for _ in range(2):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                return body["choices"][0]["message"]["content"]
            except (urllib.error.URLError, KeyError, ValueError) as exc:
                last = exc
        raise RuntimeError(f"LLM 调用失败：{last}")


class ScriptedLLM(LLMClient):
    """离线替身：按 (case_id, dimension) 返回预置文本，用于验证链路可复现。"""

    def __init__(self, outputs: Dict[Tuple[str, str], str], name: str = "scripted-offline") -> None:
        self.outputs = outputs
        self.name = name

    def complete(self, prompt: str, case_id: str = "", dimension: str = "") -> str:
        return self.outputs.get((case_id, dimension), "{}")


# --------------------------------------------------------------------------- #
# 解析与词表硬校验
# --------------------------------------------------------------------------- #
def parse_response(raw: str) -> Tuple[List[str], str]:
    """容错解析模型 JSON；失败返回空列表，不抛异常打断整批评测。"""
    match = re.search(r"\{.*\}", raw or "", re.S)
    if not match:
        return [], ""
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return [], ""
    ids = data.get("value_ids", data.get("labels", []))
    if isinstance(ids, str):
        ids = [ids]
    return [str(x).strip() for x in ids if str(x).strip()], str(data.get("basis", ""))


def validate(value_ids: Iterable[str], dimension: str,
             vocab: Dict[str, Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    """越界丢弃 + 去重 + 单值维度截断。返回 (accepted, rejected)。"""
    legal = {v["id"] for v in vocab[dimension]["values"]}
    accepted: List[str] = []
    rejected: List[str] = []
    for value_id in value_ids:
        if value_id in legal and value_id not in accepted:
            accepted.append(value_id)
        else:
            rejected.append(value_id)
    if not vocab[dimension]["multi_value"] and len(accepted) > 1:
        rejected.extend(accepted[1:])
        accepted = accepted[:1]
    return accepted, rejected


# --------------------------------------------------------------------------- #
# 打标流水线
# --------------------------------------------------------------------------- #
class TagPipeline:
    def __init__(self, conn: sqlite3.Connection, client: LLMClient) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.client = client
        self.vocab = load_vocab(conn)
        # 提案只放内存，评测/晋升都在同一次运行内完成，不再落库成空表。
        self.proposals: List[Dict[str, Any]] = []

    def run(self, case_ids: Sequence[str],
            dimensions: Sequence[str] = MODEL_DIMENSIONS) -> Dict[str, int]:
        """逐案例逐维度调用模型，通过校验的标签进入内存提案（不碰 gold 表）。"""
        stat = {"calls": 0, "accepted": 0, "rejected": 0, "parse_errors": 0}
        self.proposals = []
        for case_id in case_ids:
            case = self.conn.execute("SELECT * FROM case_record WHERE id=?", (case_id,)).fetchone()
            if case is None:
                continue
            violations = [r[0] for r in self.conn.execute(
                "SELECT legal_finding FROM case_violation WHERE case_id=?", (case_id,))]
            for dim in dimensions:
                prompt = build_prompt(case, dim, self.vocab, violations)
                raw = self.client.complete(prompt, case_id=case_id, dimension=dim)
                stat["calls"] += 1
                value_ids, basis = parse_response(raw)
                if not value_ids and not basis:
                    stat["parse_errors"] += 1
                accepted, rejected = validate(value_ids, dim, self.vocab)
                stat["accepted"] += len(accepted)
                stat["rejected"] += len(rejected)
                rows = [(v, 1) for v in accepted] or [("", 0)]
                for value_id, ok in rows:
                    self.proposals.append({
                        "case_id": case_id, "dimension": dim, "value_id": value_id,
                        "confidence": "中", "basis": basis or "模型未给出依据",
                        "model": self.client.name, "prompt_version": PROMPT_VERSION,
                        "raw_response": raw, "rejected": rejected, "accepted": ok,
                    })
        return stat


# --------------------------------------------------------------------------- #
# gold 评测
# --------------------------------------------------------------------------- #
def evaluate(conn: sqlite3.Connection, proposals: Sequence[Dict[str, Any]],
             dimensions: Sequence[str] = MODEL_DIMENSIONS) -> Dict[str, Any]:
    """按维度算 micro P/R/F1。gold 取自 entity_tag，模型产出来自内存提案。"""
    conn.row_factory = sqlite3.Row
    gold: Dict[Tuple[str, str], set] = defaultdict(set)
    pred: Dict[Tuple[str, str], set] = defaultdict(set)
    placeholders = ",".join("?" for _ in GOLD_SOURCES)
    for r in conn.execute(
            f"SELECT target_id,dimension,value_id FROM entity_tag "
            f"WHERE target_type='case' AND source IN ({placeholders})",
            GOLD_SOURCES):
        gold[(r["target_id"], r["dimension"])].add(r["value_id"])
    for r in proposals:
        if r.get("accepted") == 1 and r.get("value_id"):
            pred[(r["case_id"], r["dimension"])].add(r["value_id"])

    keys = {k for k in gold if k[1] in dimensions} | {k for k in pred if k[1] in dimensions}
    report: Dict[str, Any] = {"dimensions": {}, "overall": {}}
    agg = {"tp": 0, "fp": 0, "fn": 0}
    for dim in dimensions:
        tp = fp = fn = 0
        for key in {k for k in keys if k[1] == dim}:
            g, p = gold.get(key, set()), pred.get(key, set())
            tp += len(g & p)
            fp += len(p - g)
            fn += len(g - p)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        report["dimensions"][dim] = {"tp": tp, "fp": fp, "fn": fn,
                                     "precision": round(precision, 3),
                                     "recall": round(recall, 3),
                                     "f1": round(f1, 3)}
        agg["tp"] += tp
        agg["fp"] += fp
        agg["fn"] += fn
    p = agg["tp"] / (agg["tp"] + agg["fp"]) if agg["tp"] + agg["fp"] else 0.0
    r = agg["tp"] / (agg["tp"] + agg["fn"]) if agg["tp"] + agg["fn"] else 0.0
    report["overall"] = {"tp": agg["tp"], "fp": agg["fp"], "fn": agg["fn"],
                         "precision": round(p, 3), "recall": round(r, 3),
                         "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0}
    return report


def promote(conn: sqlite3.Connection, proposals: Sequence[Dict[str, Any]],
            dimension: str, f1: float) -> int:
    """评测达标后晋升。只增不删：绝不覆盖或删除 gold 行，避免标准答案被模型改写。"""
    if f1 < 0:
        raise ValueError("f1 非法")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    written = 0
    for p in proposals:
        if p.get("dimension") != dimension or p.get("accepted") != 1 or not p.get("value_id"):
            continue
        exists = conn.execute(
            "SELECT 1 FROM entity_tag WHERE target_type='case' AND target_id=? "
            "AND dimension=? AND value_id=?",
            (p["case_id"], p["dimension"], p["value_id"])).fetchone()
        if exists:
            continue
        conn.execute(
            "INSERT INTO entity_tag(target_type,target_id,dimension,value_id,source,"
            "confidence,basis,model,annotated_at) VALUES('case',?,?,?,'llm_api',?,?,?,?)",
            (p["case_id"], p["dimension"], p["value_id"], p["confidence"],
             p["basis"] + f" | 模型打标，评测 F1={f1:.3f}", p["model"], now))
        written += 1
    conn.commit()
    return written
