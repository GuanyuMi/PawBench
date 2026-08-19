#!/usr/bin/env python3
"""Rebuild only the ``summary`` object of a PawBench result JSON file.

The surrounding JSON text, including every entry in ``results``, is left
byte-for-byte unchanged.  This is useful after manually resuming unfinished
tasks in an existing result artifact.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any


def _number(value: Any) -> float:
    """Return a numeric value, treating missing or malformed values as zero."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _label_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    buckets: dict[str, dict[str, dict[str, float | int]]] = defaultdict(
        lambda: defaultdict(lambda: {"total": 0, "passed": 0, "score_sum": 0.0})
    )

    def add(dimension: str, label: Any, result: dict[str, Any]) -> None:
        bucket = buckets[dimension][str(label)]
        bucket["total"] += 1
        bucket["passed"] += int(bool(result.get("passed")))
        bucket["score_sum"] += _number(result.get("score"))

    for result in results:
        labels = result.get("labels")
        if not isinstance(labels, dict):
            labels = {}

        capabilities = labels.get("capabilities") or []
        if isinstance(capabilities, list):
            for capability in capabilities:
                add("capabilities", capability, result)

        modality = labels.get("modality") or {}
        if modality:
            if isinstance(modality, dict):
                add("modality_type", modality.get("type", "unknown"), result)
                channels = modality.get("channels") or []
                if isinstance(channels, list):
                    for channel in channels:
                        add("modality_channel", channel, result)
            else:
                add("modality_type", modality, result)

        for dimension in ("scenario", "complexity", "environment"):
            if (label := labels.get(dimension)):
                add(dimension, label, result)

    return {
        dimension: {
            label: {
                "total": data["total"],
                "passed": data["passed"],
                "pass_rate": round(data["passed"] / data["total"], 4),
                "avg_score": round(data["score_sum"] / data["total"], 4),
            }
            for label, data in sorted(values.items())
        }
        for dimension, values in buckets.items()
    }


def build_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Match ``pawbench.runner._write_checkpoint``'s summary calculation."""
    total_runs = len(results)
    unique_task_ids = {result.get("task_id") for result in results}
    total_time = sum(_number(result.get("execution_time")) for result in results)
    prompt_tokens = sum(_number((result.get("usage") or {}).get("prompt_tokens")) for result in results)
    completion_tokens = sum(_number((result.get("usage") or {}).get("completion_tokens")) for result in results)
    passed = sum(bool(result.get("passed")) for result in results)

    def as_int_if_whole(number: float | int) -> int | float:
        return int(number) if isinstance(number, int) or number.is_integer() else number

    return {
        "total_runs": total_runs,
        "tasks_completed": len(unique_task_ids),
        "passed": passed,
        "pass_rate": round(passed / total_runs, 4) if total_runs else 0.0,
        "avg_score": sum(_number(result.get("score")) for result in results) / total_runs if total_runs else 0.0,
        "runs_per_task": total_runs // len(unique_task_ids) if unique_task_ids else 1,
        "total_time": round(total_time, 3),
        "avg_execution_time": round(total_time / total_runs, 3) if total_runs else 0.0,
        "total_usage": {
            "prompt_tokens": as_int_if_whole(prompt_tokens),
            "completion_tokens": as_int_if_whole(completion_tokens),
            "total_tokens": as_int_if_whole(prompt_tokens + completion_tokens),
        },
        "errors": {
            "total": sum(result.get("status") == "error" for result in results),
            "timed_out": sum(bool(result.get("timed_out")) for result in results),
            "failed": sum(
                result.get("status") == "error" and not result.get("timed_out")
                for result in results
            ),
        },
        "by_label": _label_summary(results),
    }


def replace_summary_text(source: str, summary: dict[str, Any]) -> str:
    """Replace the value of the top-level ``summary`` key without reformatting JSON."""
    payload = json.loads(source)
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("expected a PawBench result JSON object with a results list")

    key = '"summary"'
    key_start = source.find(key)
    if key_start < 0:
        raise ValueError("top-level summary key not found")
    colon = source.find(":", key_start + len(key))
    if colon < 0:
        raise ValueError("summary key has no value")
    value_start = colon + 1
    while value_start < len(source) and source[value_start].isspace():
        value_start += 1
    _, value_end = json.JSONDecoder().raw_decode(source, value_start)
    formatted = json.dumps(summary, ensure_ascii=False, indent=2)
    return source[:value_start] + formatted + source[value_end:]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result_json", type=Path, help="PawBench result JSON to update")
    parser.add_argument("--check", action="store_true", help="report whether summary is current; do not write")
    args = parser.parse_args()

    source = args.result_json.read_text(encoding="utf-8")
    payload = json.loads(source)
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise SystemExit("error: expected a PawBench result JSON object with a results list")
    summary = build_summary(payload["results"])
    updated = replace_summary_text(source, summary)

    if args.check:
        if updated == source:
            print(f"summary is current: {args.result_json}")
            return
        raise SystemExit(f"summary is stale: {args.result_json}")

    args.result_json.write_text(updated, encoding="utf-8")
    print(f"updated summary only: {args.result_json}")


if __name__ == "__main__":
    main()
