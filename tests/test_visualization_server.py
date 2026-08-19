from __future__ import annotations

import hashlib
import http.client
import json
import threading
from pathlib import Path

import pytest

from visualization.server import ApiError, ResultsStore, create_server


def _result(
    task_id: str,
    *,
    score: float = 0.5,
    status: str = "success",
    run_index: int = 1,
) -> dict[str, object]:
    return {
        "task_id": task_id,
        "task_name": f"任务 {task_id}",
        "score": score,
        "max_score": 1.0,
        "passed": score >= 0.8,
        "grading_type": "hybrid",
        "breakdown": {"automated.test": score, "llm_judge.quality": score},
        "notes": f"第 {run_index} 次运行",
        "execution_time": 10.0 + run_index,
        "status": status,
        "usage": {
            "prompt_tokens": 100 * run_index,
            "completion_tokens": 20 * run_index,
            "total_tokens": 120 * run_index,
        },
        "transcript_length": 3,
        "timed_out": False,
        "error": "",
        "anomaly": {"is_anomalous": False, "has_error": False, "items": []},
        "labels": {"complexity": "medium", "capabilities": ["Tool_Use"]},
    }


def _write_run(
    root: Path,
    run_name: str,
    model: str,
    results: list[dict[str, object]],
    *,
    runs_per_task: int = 1,
) -> Path:
    output_dir = root / run_name / "pawbench" / model / "openclaw"
    output_dir.mkdir(parents=True)
    result_path = output_dir / f"{run_name}.json"
    passed = sum(bool(result["passed"]) for result in results)
    payload = {
        "benchmark": "pawbench",
        "model": f"custom/{model}",
        "timestamp": "2026-08-12T12:00:00",
        "summary": {
            "total_runs": len(results),
            "tasks_completed": len({result["task_id"] for result in results}),
            "passed": passed,
            "pass_rate": passed / len(results) if results else 0,
            "avg_score": sum(float(result["score"]) for result in results) / len(results),
            "runs_per_task": runs_per_task,
            "total_time": sum(float(result["execution_time"]) for result in results),
            "avg_execution_time": 11.0,
            "total_usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            "errors": {"total": 0, "timed_out": 0, "failed": 0},
            "by_label": {"complexity": {"medium": {"total": len(results), "avg_score": 0.5}}},
        },
        "results": results,
    }
    result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return result_path


def _write_transcript(path: Path, entries: list[object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) if not isinstance(entry, str) else entry for entry in entries)
        + "\n",
        encoding="utf-8",
    )


def _write_dataset(root: Path, task_id: str = "task") -> tuple[Path, Path]:
    tasks_dir = root / "tasks"
    asset_dir = root / "assets" / "T001_test_sample"
    tasks_dir.mkdir(parents=True)
    asset_dir.mkdir(parents=True)
    asset = asset_dir / "资料.txt"
    asset.write_text("只读资产", encoding="utf-8")
    (tasks_dir / "T001_test_sample.md").write_text(
        f"""---
id: {task_id}
name: 完整任务
category: Testing
grading_type: hybrid
timeout_seconds: 120
grading_weights:
  automated: 0.4
  llm_judge: 0.6
workspace_files:
- source: assets/T001_test_sample/资料.txt
  dest: 资料.txt
labels:
  complexity: L2
  scenario: Testing/Read_Only
  capabilities:
  - Tool_Use
  - Planning
---

## Prompt

完成这个任务。

## Expected Behavior

读取相关文件。

## Grading Criteria

- [ ] 文件已读取

## Automated Checks

```python
assert True
```
""",
        encoding="utf-8",
    )
    return root, asset


def test_discovery_ignores_non_results_and_reports_broken_checkpoint(tmp_path: Path) -> None:
    result_path = _write_run(tmp_path, "20260812_120000", "Qwen-测试", [_result("任务一")])
    (tmp_path / "unrelated.json").write_text('{"hello": "world"}', encoding="utf-8")
    broken = result_path.parent / "20260812_120001.json"
    broken.write_text('{"benchmark":"pawbench",', encoding="utf-8")
    (result_path.parent / "transcripts" / "ignored.json").parent.mkdir(parents=True)
    (result_path.parent / "transcripts" / "ignored.json").write_text("not json", encoding="utf-8")

    payload = ResultsStore(tmp_path).list_runs()

    assert len(payload["runs"]) == 1
    run = payload["runs"][0]
    assert run["model"] == "custom/Qwen-测试"
    assert run["harness"] == "openclaw"
    assert run["total_runs"] == 1
    assert len(payload["warnings"]) == 1
    assert payload["warnings"][0]["path"].endswith("20260812_120001.json")


def test_single_run_transcript_parses_all_observed_content_types(tmp_path: Path) -> None:
    result_path = _write_run(tmp_path, "20260812_120000", "Qwen", [_result("中文-task")])
    transcript_path = result_path.parent / "transcripts" / "中文-task.jsonl"
    entries = [
        {"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": "你好"}]}},
        {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "分析"},
                    {"type": "toolCall", "name": "read", "arguments": {"path": "a.txt"}},
                    {"type": "text", "text": "完成"},
                ],
            },
        },
        {"type": "message", "message": {"role": "toolResult", "content": [{"type": "text", "text": "内容"}]}},
    ]
    _write_transcript(transcript_path, entries)
    store = ResultsStore(tmp_path)
    run = store.list_runs()["runs"][0]
    trial = store.get_run_detail(run["run_id"])["trials"][0]

    transcript = store.get_transcript(run["run_id"], trial["trial_id"])

    assert transcript["status"] == "ok"
    assert transcript["event_count"] == 3
    assert transcript["events"][1]["event"]["message"]["content"][0]["type"] == "thinking"


def test_multi_run_transcripts_map_to_run_suffix_and_malformed_lines_survive(
    tmp_path: Path,
) -> None:
    results = [
        _result("repeat", score=0.2, run_index=1),
        _result("repeat", score=0.8, run_index=2),
    ]
    result_path = _write_run(tmp_path, "20260812_120000", "Qwen", results, runs_per_task=2)
    transcript_dir = result_path.parent / "transcripts"
    _write_transcript(
        transcript_dir / "repeat_run1.jsonl",
        [{"type": "message", "message": {"role": "user", "content": "one"}}],
    )
    _write_transcript(
        transcript_dir / "repeat_run2.jsonl",
        ["{broken", {"type": "message", "message": {"role": "assistant", "content": "two"}}],
    )
    store = ResultsStore(tmp_path)
    run = store.list_runs()["runs"][0]
    trials = store.get_run_detail(run["run_id"])["trials"]

    first = store.get_transcript(run["run_id"], trials[0]["trial_id"])
    second = store.get_transcript(run["run_id"], trials[1]["trial_id"])

    assert first["status"] == "ok" and first["run_index"] == 1
    assert second["status"] == "malformed" and second["run_index"] == 2
    assert second["event_count"] == 1
    assert second["errors"][0]["line"] == 1


def test_missing_transcript_has_explicit_status(tmp_path: Path) -> None:
    _write_run(tmp_path, "20260812_120000", "Qwen", [_result("missing")])
    store = ResultsStore(tmp_path)
    run = store.list_runs()["runs"][0]
    trial = store.get_run_detail(run["run_id"])["trials"][0]

    transcript = store.get_transcript(run["run_id"], trial["trial_id"])

    assert transcript == {
        "status": "missing",
        "trial_id": trial["trial_id"],
        "task_id": "missing",
        "source_task_id": "missing",
        "run_index": 1,
        "events": [],
        "errors": [],
    }


def test_task_definition_enriches_labels_and_exposes_only_indexed_assets(tmp_path: Path) -> None:
    results_dir = tmp_path / "results"
    data_dir, asset = _write_dataset(tmp_path / "data", "task")
    result_path = _write_run(results_dir, "20260812_120000", "Qwen", [_result("task")])
    _write_transcript(
        result_path.parent / "transcripts" / "sample.jsonl",
        [{"type": "message", "message": {"role": "assistant", "content": "matched by source name"}}],
    )
    store = ResultsStore(results_dir, data_dir)
    run = store.list_runs()["runs"][0]
    trial = store.get_run_detail(run["run_id"])["trials"][0]

    task = store.get_task(run["run_id"], trial["trial_id"])

    assert task["status"] == "ok"
    assert task["pawbench_id"] == "T001"
    assert task["source_benchmark"] == "test"
    assert task["source_name"] == "sample"
    assert task["source_task_id"] == "task"
    assert task["metadata"]["name"] == "完整任务"
    assert task["metadata"]["grading_weights"] == {"automated": "0.4", "llm_judge": "0.6"}
    assert task["labels"] == {"complexity": "L2", "scenario": "Testing/Read_Only", "capabilities": ["Tool_Use", "Planning"]}
    assert task["sections"]["Prompt"] == "完成这个任务。"
    assert task["sections"]["Automated Checks"].startswith("```python")
    assert len(task["assets"]) == 1
    assert store.get_task_asset(run["run_id"], trial["trial_id"], task["assets"][0]["asset_id"]) == asset.resolve()
    assert trial["task_definition_available"] is True
    assert trial["asset_count"] == 1
    assert trial["task_id"] == "T001"
    assert trial["source_task_id"] == "task"
    transcript = store.get_transcript(run["run_id"], trial["trial_id"])
    assert transcript["status"] == "ok"
    assert transcript["events"][0]["event"]["message"]["content"] == "matched by source name"

    with pytest.raises(ApiError) as unknown_asset:
        store.get_task_asset(run["run_id"], trial["trial_id"], "../../etc/passwd")
    assert unknown_asset.value.status == 404


def test_label_slices_use_catalog_labels_and_average_trials_per_task(tmp_path: Path) -> None:
    results_dir = tmp_path / "results"
    data_dir, _ = _write_dataset(tmp_path / "data", "task")
    _write_run(
        results_dir,
        "20260812_120000",
        "Qwen",
        [_result("task", score=0.2, run_index=1), _result("task", score=0.8, run_index=2)],
        runs_per_task=2,
    )
    store = ResultsStore(results_dir, data_dir)
    run_id = store.list_runs()["runs"][0]["run_id"]

    slices = store.get_run_detail(run_id)["by_label"]

    assert set(slices) == {"complexity", "capabilities"}
    assert slices["complexity"] == {
        "L2": {"total": 1, "passed": 0, "pass_rate": 0.0, "avg_score": pytest.approx(0.5)}
    }
    assert slices["capabilities"]["Tool_Use"]["total"] == 1
    assert slices["capabilities"]["Planning"]["avg_score"] == pytest.approx(0.5)
    assert "medium" not in slices["complexity"]


def test_comparison_aligns_missing_tasks_and_aggregates_repeated_trials(tmp_path: Path) -> None:
    _write_run(
        tmp_path,
        "20260812_120000",
        "Qwen-A",
        [_result("shared", score=0.2, run_index=1), _result("shared", score=0.8, run_index=2), _result("only-a")],
        runs_per_task=2,
    )
    _write_run(tmp_path, "20260812_130000", "Qwen-B", [_result("shared", score=1.0), _result("only-b")])
    store = ResultsStore(tmp_path)
    runs = store.list_runs()["runs"]

    comparison = store.compare([run["run_id"] for run in runs])

    rows = {row["task_id"]: row for row in comparison["rows"]}
    assert set(rows) == {"shared", "only-a", "only-b"}
    a_run = next(run for run in runs if run["model"].endswith("Qwen-A"))
    b_run = next(run for run in runs if run["model"].endswith("Qwen-B"))
    assert rows["shared"]["runs"][a_run["run_id"]]["score"] == pytest.approx(0.5)
    assert rows["shared"]["runs"][a_run["run_id"]]["n_trials"] == 2
    assert rows["only-a"]["runs"][b_run["run_id"]] is None


def test_refresh_observes_checkpoint_growth_and_ids_remain_stable(tmp_path: Path) -> None:
    result_path = _write_run(tmp_path, "20260812_120000", "Qwen", [_result("first")])
    store = ResultsStore(tmp_path)
    before = store.list_runs()["runs"][0]
    before_trial = store.get_run_detail(before["run_id"])["trials"][0]
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    payload["results"].append(_result("second"))
    payload["summary"]["total_runs"] = 2
    payload["summary"]["tasks_completed"] = 2
    result_path.write_text(json.dumps(payload), encoding="utf-8")

    after = store.list_runs()["runs"][0]
    after_trials = store.get_run_detail(after["run_id"])["trials"]

    assert after["run_id"] == before["run_id"]
    assert after["total_runs"] == 2
    assert after_trials[0]["trial_id"] == before_trial["trial_id"]
    assert {trial["task_id"] for trial in after_trials} == {"first", "second"}


def test_unknown_ids_and_compare_validation_are_rejected(tmp_path: Path) -> None:
    _write_run(tmp_path, "20260812_120000", "Qwen", [_result("task")])
    store = ResultsStore(tmp_path)
    run = store.list_runs()["runs"][0]

    with pytest.raises(ApiError) as unknown_run:
        store.get_run_detail("../../etc/passwd")
    assert unknown_run.value.status == 404

    with pytest.raises(ApiError) as unknown_trial:
        store.get_transcript(run["run_id"], "../../etc/passwd")
    assert unknown_trial.value.status == 404

    with pytest.raises(ApiError) as too_few:
        store.compare([run["run_id"]])
    assert too_few.value.status == 400


def test_transcript_symlink_outside_run_is_not_read(tmp_path: Path) -> None:
    result_path = _write_run(tmp_path, "20260812_120000", "Qwen", [_result("secret")])
    outside = tmp_path.parent / f"{tmp_path.name}-outside.jsonl"
    outside.write_text('{"secret":"must not leak"}\n', encoding="utf-8")
    transcript_dir = result_path.parent / "transcripts"
    transcript_dir.mkdir()
    (transcript_dir / "secret.jsonl").symlink_to(outside)
    store = ResultsStore(tmp_path)
    run = store.list_runs()["runs"][0]
    trial = store.get_run_detail(run["run_id"])["trials"][0]

    transcript = store.get_transcript(run["run_id"], trial["trial_id"])

    assert transcript["status"] == "missing"


def test_result_symlink_outside_root_is_not_discovered(tmp_path: Path) -> None:
    outside_root = tmp_path.parent / f"{tmp_path.name}-outside-results"
    outside_result = _write_run(
        outside_root, "20260812_120000", "Outside", [_result("secret")]
    )
    linked_dir = tmp_path / "20260812_120000" / "pawbench" / "Outside" / "openclaw"
    linked_dir.mkdir(parents=True)
    (linked_dir / "20260812_120000.json").symlink_to(outside_result)

    payload = ResultsStore(tmp_path).list_runs()

    assert payload["runs"] == []


def test_http_api_supports_only_get_and_head(tmp_path: Path) -> None:
    _write_run(tmp_path, "20260812_120000", "Qwen", [_result("task")])
    server = create_server(tmp_path, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        connection.request("GET", "/api/runs")
        response = connection.getresponse()
        body = json.loads(response.read())
        assert response.status == 200
        assert len(body["runs"]) == 1
        assert response.getheader("Content-Security-Policy")

        connection.request("HEAD", "/api/runs")
        response = connection.getresponse()
        assert response.status == 200
        assert response.read() == b""

        connection.request("POST", "/api/runs", body=b"{}")
        response = connection.getresponse()
        assert response.status == 405
        assert response.getheader("Allow") == "GET, HEAD"
        response.read()
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_current_results_integration_smoke_and_read_only() -> None:
    results_dir = Path(__file__).resolve().parents[1] / "results"
    if not results_dir.is_dir():
        pytest.skip("repository results directory is not present")
    before = {
        path.relative_to(results_dir): (
            path.stat().st_mtime_ns,
            path.stat().st_size,
            hashlib.sha256(path.read_bytes()).digest(),
        )
        for path in results_dir.rglob("*")
        if path.is_file()
    }
    data_dir = Path(__file__).resolve().parents[1] / "data" / "pawbench-v1.0"
    store = ResultsStore(results_dir, data_dir)
    runs = store.list_runs()["runs"]
    assert runs
    details = [store.get_run_detail(run["run_id"]) for run in runs]
    assert any(len(detail["trials"]) >= 150 for detail in details)
    full = next(detail for detail in details if len(detail["trials"]) == 150)
    assert {level: stats["total"] for level, stats in full["by_label"]["complexity"].items()} == {
        "L1": 12,
        "L2": 29,
        "L3": 109,
    }
    assert full["by_label"]["capabilities"]["Tool_Use"]["total"] == 149
    sample = next(detail for detail in details if detail["trials"])
    transcript = store.get_transcript(sample["run_id"], sample["trials"][0]["trial_id"])
    assert transcript["status"] in {"ok", "malformed", "missing"}
    su7 = next(trial for detail in details for trial in detail["trials"] if trial["task_id"] == "T013")
    assert su7["source_benchmark"] == "claweval"
    assert su7["source_name"] == "M099_su7_price_from_image_zh"
    assert su7["source_task_id"] == "M099_su7_price_from_image_zh"
    after = {
        path.relative_to(results_dir): (
            path.stat().st_mtime_ns,
            path.stat().st_size,
            hashlib.sha256(path.read_bytes()).digest(),
        )
        for path in results_dir.rglob("*")
        if path.is_file()
    }
    assert after == before
