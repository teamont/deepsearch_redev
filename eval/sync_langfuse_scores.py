#!/usr/bin/env python3
"""Write Promptfoo pass/fail scores back to Langfuse traces.

Promptfoo is still the CI gate. This script closes the loop by attaching
`eval_pass` and `eval_score` to the Langfuse trace returned by the agent.

Usage:
    .venv/bin/python eval/sync_langfuse_scores.py --dry-run
    .venv/bin/python eval/sync_langfuse_scores.py
    .venv/bin/python eval/sync_langfuse_scores.py --report eval/reports/ci-full.json
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = PROJECT_ROOT / "eval" / "reports" / "baseline.json"
DEFAULT_ENV = PROJECT_ROOT / ".env"


def parse_result(row: dict) -> dict | None:
    response = row.get("response") or {}
    output = response.get("output")
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except json.JSONDecodeError:
            return None
    if not isinstance(output, dict) or not output.get("trace_id"):
        return None

    grading = row.get("gradingResult") or {}
    variables = row.get("vars") or {}
    case_id = variables.get("case_id") or (row.get("testCase") or {}).get("description")
    return {
        "trace_id": output["trace_id"],
        "case_id": str(case_id or "unknown"),
        "passed": bool(row.get("success")),
        "score": float(row.get("score") or 0),
        "reason": row.get("failureReason") or grading.get("reason") or "",
        "description": (row.get("testCase") or {}).get("description", ""),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    report = json.loads(args.report.read_text(encoding="utf-8"))
    rows = report.get("results", {}).get("results", [])
    eval_id = report.get("evalId") or "unknown"
    parsed = [item for row in rows if (item := parse_result(row))]
    skipped = len(rows) - len(parsed)

    print(
        f"{args.report}: {len(rows)} rows, {len(parsed)} with trace_id, "
        f"{skipped} skipped, eval_id={eval_id}"
    )
    if args.dry_run:
        for item in parsed[:5]:
            print(
                f"  {item['case_id']}: trace={item['trace_id']} "
                f"pass={int(item['passed'])} score={item['score']}"
            )
        print("Dry run: no scores uploaded")
        return

    load_dotenv(args.env_file, override=False)
    if not os.environ.get("LANGFUSE_PUBLIC_KEY") or not os.environ.get("LANGFUSE_SECRET_KEY"):
        print("Langfuse keys are not configured; skipping score sync")
        return

    from langfuse import Langfuse
    from langfuse.api.scores.types.create_score_request import CreateScoreRequest

    client = Langfuse()
    environment = os.environ.get("LANGFUSE_TRACING_ENVIRONMENT", "eval")
    common_metadata = {
        "source": "promptfoo",
        "eval_id": eval_id,
    }
    requests = []
    for item in parsed:
        metadata = {
            **common_metadata,
            "case_id": item["case_id"],
            "description": item["description"],
        }
        comment = item["reason"] if not item["passed"] else "Promptfoo passed"
        for name, value in (
            ("eval_pass", 1.0 if item["passed"] else 0.0),
            ("eval_score", item["score"]),
        ):
            requests.append(
                CreateScoreRequest(
                    trace_id=item["trace_id"],
                    name=name,
                    value=value,
                    comment=str(comment),
                    environment=environment,
                    metadata=metadata,
                )
            )

    uploaded = 0
    for start in range(0, len(requests), 50):
        chunk = requests[start : start + 50]
        result = client.api.scores.create(request=chunk)
        if hasattr(result, "accepted"):
            uploaded += result.accepted
            if getattr(result, "rejected", 0):
                print(f"Rejected scores: {result.rejected}; errors={result.errors}")
        else:
            uploaded += len(chunk)
            print(f"Langfuse accepted batch: {getattr(result, 'message', 'ok')}")
    client.flush()
    print(f"Uploaded {uploaded} scores to Langfuse (environment={environment})")


if __name__ == "__main__":
    main()
