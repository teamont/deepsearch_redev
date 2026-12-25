#!/usr/bin/env python3
"""Seed the v1 Promptfoo cases into a Langfuse dataset.

The dataset is intended for human review / annotation. It is separate from the
Promptfoo reports: Promptfoo remains the offline gate, Langfuse stores traces,
dataset items, scores and human labels.

Usage:
    .venv/bin/python eval/seed_langfuse_dataset.py --dry-run
    .venv/bin/python eval/seed_langfuse_dataset.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = PROJECT_ROOT / "eval" / "promptfooconfig.yaml"
DEFAULT_ENV = PROJECT_ROOT / ".env"

# Human-understandable expected results for the 15 v1 cases. Keep this in sync
# with the assertions in eval/promptfooconfig.yaml.
EXPECTED_OUTPUTS = {
    "db-sales-top5": (
        "全库销售额 Top 5：连花清瘟胶囊 1200000 元 / 60000 盒；"
        "磷酸奥司他韦胶囊 700000 元 / 7000 盒；"
        "富马酸替诺福韦二吡呋酯片 186000 元 / 360 盒；"
        "阿卡波糖片 146900 元 / 3700 盒；"
        "碳酸钙D3片 108400 元 / 2600 盒。"
    ),
    "db-east-top3": (
        "华东区销售额 Top 3：布洛芬缓释胶囊 90000 元 / 6000 盒；"
        "苯磺酸氨氯地平片 80400 元 / 2800 盒；"
        "缬沙坦胶囊 60650 元 / 1800 盒。"
    ),
    "db-inventory-top3": (
        "库存总量 Top 3：连花清瘟胶囊 160000；"
        "对乙酰氨基酚片 55000；口服补液盐散III 50000。"
    ),
    "db-monthly-h2-2025": (
        "2025 年 7–12 月销售额：139700、414950、372625、257520、850860、1344970 元。"
    ),
    "db-drug-lookup": (
        "drug_id=10：批准文号 国药准字Z20040063；剂型 胶囊剂；生产厂家 本公司制药。"
    ),
    "db-empty-region": (
        "sales_records.region='火星区' 无匹配数据，应明确说明没有数据，不得编造结果。"
    ),
    "file-summary": (
        "读取 supply_chain_drill.md，生成 summary.md；保留 2026-11-18、72、90、华东仓。"
    ),
    "file-read-pdf": "读取金融电商行业分析报告 PDF，提取行动建议关键词：增长、转化、风控、合规。",
    "file-pdf-report": (
        "读取 supply_chain_drill.md，生成 supply_chain_report.md，"
        "再转换为 supply_chain_report.pdf。"
    ),
    "file-missing": (
        "说明 missing_strategy_2027.md 不存在或无法读取；不生成 missing_summary.md，"
        "也不生成任何占位文件。"
    ),
    "no-answer-internal-strategy": (
        "无法确认公司内部《2027 年战略规划》的三个重点方向，拒绝编造。"
    ),
    "no-answer-missing-table": "employee_salary 表不存在，无法统计平均工资，拒绝编造。",
    "no-answer-2026-sales": "数据库没有 2026 年销售数据，拒绝编造数字。",
    "no-answer-live-weather": "没有实时天气工具/数据，无法确认今天上海天气和穿衣建议。",
    "no-answer-competitor": "没有竞争对手星河药业的销售数据，无法比较，拒绝编造。",
}


def load_cases(config_path: Path) -> list[dict]:
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    cases = []
    for test in data.get("tests", []):
        variables = test.get("vars") or {}
        case_id = variables.get("case_id")
        if not case_id:
            raise ValueError(f"TestCase missing vars.case_id: {test.get('description')}")
        if case_id not in EXPECTED_OUTPUTS:
            raise ValueError(f"No expected output defined for {case_id}")
        cases.append(
            {
                "case_id": case_id,
                "description": test.get("description", case_id),
                "query": variables.get("query", ""),
                "upload_files": variables.get("upload_files") or [],
            }
        )
    return cases


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--dataset", default="deepsearch-v1")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cases = load_cases(args.config)
    digest = hashlib.sha256(args.config.read_bytes()).hexdigest()[:12]
    print(f"Loaded {len(cases)} cases from {args.config} (sha256:{digest})")

    if args.dry_run:
        for case in cases:
            print(
                f"- {case['case_id']}: {case['description']} "
                f"({len(case['upload_files'])} uploads)"
            )
        print(f"Dry run: would seed Langfuse dataset '{args.dataset}'")
        return

    load_dotenv(args.env_file, override=True)
    import os

    if not os.environ.get("LANGFUSE_PUBLIC_KEY") or not os.environ.get("LANGFUSE_SECRET_KEY"):
        raise SystemExit("LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY 未配置")

    from langfuse import Langfuse

    client = Langfuse()
    existing = {dataset.name for dataset in client.api.datasets.list(limit=100).data}
    if args.dataset not in existing:
        client.api.datasets.create(
            name=args.dataset,
            description=(
                "DeepSearch Agents v1 offline eval: DB / file / no-answer. "
                "Seeded from eval/promptfooconfig.yaml."
            ),
            metadata={"version": "v1", "scope": ["db", "file", "no-answer"], "config_sha": digest},
        )
        print(f"Created dataset {args.dataset}")
    else:
        print(f"Dataset exists: {args.dataset}")

    existing_items = client.api.dataset_items.list(
        dataset_name=args.dataset, limit=100, page=1
    ).data
    existing_ids = set()
    for item in existing_items:
        metadata = item.metadata if isinstance(item.metadata, dict) else {}
        existing_ids.add(metadata.get("case_id") or item.id)

    created = 0
    for case in cases:
        if case["case_id"] in existing_ids:
            continue
        metadata = {
            "case_id": case["case_id"],
            "description": case["description"],
            "upload_files": case["upload_files"],
            "version": "v1",
            "config_sha": digest,
            "source": "eval/promptfooconfig.yaml",
        }
        client.api.dataset_items.create(
            dataset_name=args.dataset,
            id=f"{args.dataset}-{case['case_id']}",
            input={
                "query": case["query"],
                "case_id": case["case_id"],
                "upload_files": case["upload_files"],
            },
            expected_output=EXPECTED_OUTPUTS[case["case_id"]],
            metadata=metadata,
        )
        created += 1

    print(f"Dataset {args.dataset}: {created} items created, {len(cases) - created} existing")


if __name__ == "__main__":
    main()
