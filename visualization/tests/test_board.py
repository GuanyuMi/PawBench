from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


VISUALIZATION_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VISUALIZATION_DIR))

from server import ResultsStore, ThreadingHTTPServer, make_handler  # noqa: E402


class BoardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.results = root / "results"
        self.submissions = root / "submissions"
        self.data = root / "data"
        self.tasks = self.data / "tasks"
        self.results.mkdir()
        self.submissions.mkdir()
        self.tasks.mkdir(parents=True)
        for task_id, source_name, complexity in (
            ("T001", "alpha", "L1"),
            ("T002", "beta", "L2"),
            ("T003", "gamma", "L3"),
        ):
            (self.tasks / f"{task_id}_demo_{source_name}.md").write_text(
                "---\n"
                f"id: demo-{source_name}\n"
                f"name: {source_name.title()}\n"
                "labels:\n"
                f"  complexity: {complexity}\n"
                "  capabilities:\n"
                "    - testing\n"
                "---\n"
                "## Prompt\n"
                f"Run {source_name}.\n",
                encoding="utf-8",
            )

        result_dir = self.results / "20260101" / "pawbench" / "Qwen-Local" / "openclaw"
        result_dir.mkdir(parents=True)
        transcript_dir = result_dir / "transcripts"
        transcript_dir.mkdir()
        (transcript_dir / "alpha.jsonl").write_text(
            '{"type":"message","message":{"role":"user"}}\n'
            '{"type":"message","message":{"role":"assistant"}}\n'
            '{"type":"toolResult"}\n'
            '{"type":"message","message":{"role":"assistant"}}\n',
            encoding="utf-8",
        )
        (transcript_dir / "beta.jsonl").write_text(
            '{"type":"message","message":{"role":"assistant"}}\n'
            '{"type":"message","message":{"role":"assistant"}}\n'
            '{"type":"message","message":{"role":"assistant"}}\n',
            encoding="utf-8",
        )
        (result_dir / "20260101.json").write_text(json.dumps({
            "benchmark": "pawbench",
            "model": "custom/qwen-local",
            "timestamp": "2026-01-01T00:00:00Z",
            "summary": {"runs_per_task": 2, "errors": {"total": 1}},
            "results": [
                {"task_id": "alpha", "score": 0.2, "passed": False, "usage": {"total_tokens": 100, "estimated": True}},
                {"task_id": "alpha", "score": 0.6, "passed": True, "usage": {"prompt_tokens": 100, "completion_tokens": 200}},
                {"task_id": "beta", "score": 0.8, "passed": True, "usage": {"total_tokens": 500}},
            ],
        }), encoding="utf-8")

        for name, updated, score in (
            ("old", "2026-01-01", 0.7),
            ("new", "2026-02-01", 0.75),
        ):
            (self.submissions / f"{name}.json").write_text(json.dumps({
                "run": name,
                "model": "big-model",
                "harness": "hermes",
                "overall": score,
                "tasks": 3,
                "tasks_total": 3,
                "tasks_errored": 0,
                "tasks_missing": 0,
                "updated": updated,
                "by_complexity": {"L1": score - 0.1, "L2": score, "L3": score + 0.1},
            }), encoding="utf-8")
        self.new_submission = self.submissions / "new.json"
        (self.submissions / "broken.json").write_text("{broken", encoding="utf-8")
        outside = root / "outside.json"
        outside.write_text(json.dumps({"model": "escape", "harness": "x", "overall": 1}), encoding="utf-8")
        (self.submissions / "escape.json").symlink_to(outside)

        self.metadata = root / "models.json"
        self.metadata.write_text(json.dumps({"models": {
            "qwen-local": {"display_name": "Qwen Local", "params_b": 2, "size_status": "declared"},
            "big-model": {"display_name": "Big Model", "params_b": 1000, "size_status": "estimated"},
        }}), encoding="utf-8")
        self.store = ResultsStore(self.results, self.data, self.submissions, self.metadata)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_board_recomputes_local_scores_and_marks_partial(self) -> None:
        payload = self.store.board()
        local = next(point for point in payload["points"] if point["source"] == "local")
        self.assertAlmostEqual(local["scores"]["overall"], 0.6)
        self.assertAlmostEqual(local["scores"]["L1"], 0.4)
        self.assertAlmostEqual(local["scores"]["L2"], 0.8)
        self.assertIsNone(local["scores"]["L3"])
        self.assertEqual((local["tasks_completed"], local["tasks_total"]), (2, 3))
        self.assertTrue(local["partial"])
        self.assertEqual(local["size"]["region"], "small")
        metrics = local["token_metrics"]
        self.assertEqual(set(metrics), {"overall", "L1", "L2"})
        self.assertAlmostEqual(metrics["overall"]["score"], 0.6)
        self.assertEqual(metrics["overall"]["tokens_per_task"], 350)
        self.assertEqual(metrics["overall"]["tasks"], 2)
        self.assertTrue(metrics["overall"]["usage_estimated"])
        self.assertEqual(metrics["L1"]["tokens_per_task"], 200)
        self.assertEqual(metrics["L2"]["tokens_per_task"], 500)
        turns = local["turn_metrics"]
        self.assertEqual(turns["overall"]["assistant_turns_per_task"], 2.5)
        self.assertEqual(turns["L1"]["assistant_turns_per_task"], 2)
        self.assertEqual(turns["L2"]["assistant_turns_per_task"], 3)

    def test_submission_deduplication_warnings_and_symlink_boundary(self) -> None:
        payload = self.store.board()
        submissions = [point for point in payload["points"] if point["source"] == "submission"]
        self.assertEqual(len(submissions), 1)
        self.assertEqual(submissions[0]["run"], "new")
        self.assertEqual(submissions[0]["scores"]["overall"], 0.75)
        self.assertEqual(submissions[0]["size"]["region"], "large")
        self.assertTrue(any(warning["path"] == "broken.json" for warning in payload["warnings"]))
        self.assertFalse(any(point["model"] == "escape" for point in payload["points"]))

    def test_unknown_model_metadata_has_explicit_fallback(self) -> None:
        metadata = self.store.model_catalog.get("not-registered")
        self.assertEqual(metadata["region"], "unknown")
        self.assertEqual(metadata["size_status"], "unknown")
        self.assertIsNone(metadata["params_b"])

    def test_submission_checkpoint_refreshes_after_file_change(self) -> None:
        self.assertEqual(
            next(point for point in self.store.board()["points"] if point["source"] == "submission")["scores"]["overall"],
            0.75,
        )
        payload = json.loads(self.new_submission.read_text(encoding="utf-8"))
        payload["overall"] = 0.77
        self.new_submission.write_text(json.dumps(payload), encoding="utf-8")
        stat = self.new_submission.stat()
        os.utime(self.new_submission, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertEqual(
            next(point for point in self.store.board()["points"] if point["source"] == "submission")["scores"]["overall"],
            0.77,
        )

    def test_latest_local_run_wins_and_can_be_complete(self) -> None:
        latest_dir = self.results / "20260102" / "pawbench" / "Qwen-Local" / "openclaw"
        latest_dir.mkdir(parents=True)
        (latest_dir / "20260102.json").write_text(json.dumps({
            "benchmark": "pawbench",
            "model": "custom/qwen-local",
            "timestamp": "2026-01-02T00:00:00Z",
            "summary": {"runs_per_task": 1, "errors": {"total": 0}},
            "results": [
                {"task_id": "alpha", "score": 0.9, "passed": True, "usage": {"total_tokens": 100}},
                {"task_id": "beta", "score": 0.9, "passed": True, "usage": {"total_tokens": 200}},
                {"task_id": "gamma", "score": 0.9, "passed": True, "usage": {"total_tokens": 300}},
            ],
        }), encoding="utf-8")
        local = next(point for point in self.store.board()["points"] if point["source"] == "local")
        self.assertEqual(local["run"], "20260102")
        self.assertAlmostEqual(local["scores"]["overall"], 0.9)
        self.assertFalse(local["partial"])
        self.assertEqual(set(local["token_metrics"]), {"overall", "L1", "L2", "L3"})
        self.assertEqual(local["token_metrics"]["overall"]["tokens_per_task"], 200)

    def test_board_http_is_get_head_only(self) -> None:
        handler = make_handler(self.store, VISUALIZATION_DIR)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(f"{base}/api/board") as response:
                payload = json.loads(response.read())
                self.assertEqual(response.status, 200)
                self.assertEqual(len(payload["points"]), 2)
                self.assertNotIn("task_points", payload)
            with urlopen(Request(f"{base}/api/board", method="HEAD")) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b"")
            with self.assertRaises(HTTPError) as denied:
                urlopen(Request(f"{base}/api/board", data=b"{}", method="POST"))
            self.assertEqual(denied.exception.code, 405)
            self.assertEqual(denied.exception.headers.get("Allow"), "GET, HEAD")
            with self.assertRaises(HTTPError) as missing:
                urlopen(f"{base}/api/not-found")
            self.assertEqual(missing.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
