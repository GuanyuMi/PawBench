#!/usr/bin/env python3
"""Read-only local web viewer for PawBench result directories.

The server intentionally uses only the Python standard library.  It discovers
PawBench checkpoint JSON files below ``results/`` and exposes a small JSON API;
transcripts are parsed lazily only when a trial is opened.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import mimetypes
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit


EXCLUDED_RESULT_DIRS = {"transcripts", "workspaces", "docker_images", "artifacts"}
HIDDEN_ANOMALY_IDS = frozenset({"SHORT_TRANSCRIPT"})
STATIC_FILES = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/styles.css": "styles.css"}


class ApiError(Exception):
    """An expected API error with an HTTP status code."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class TrialRecord:
    trial_id: str
    task_id: str
    source_task_id: str
    task_name: str
    run_index: int
    result: dict[str, Any]
    task: TaskRecord | None


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    result_path: Path
    relative_path: str
    payload: dict[str, Any]
    run_name: str
    harness: str
    model: str
    benchmark: str
    trials: tuple[TrialRecord, ...]
    mtime_ns: int


@dataclass(frozen=True)
class TaskRecord:
    pawbench_id: str
    source_benchmark: str
    source_name: str
    frontmatter_id: str
    source_path: Path
    payload: dict[str, Any]
    assets: dict[str, Path]

    @property
    def match_keys(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((self.pawbench_id, self.frontmatter_id, self.source_name)))


def _stable_id(kind: str, value: str) -> str:
    digest = hashlib.sha256(f"{kind}\0{value}".encode("utf-8")).hexdigest()
    return digest[:20]


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _number(value: Any, default: float = 0.0) -> float:
    return float(value) if _is_number(value) else default


def _integer(value: Any, default: int = 0) -> int:
    return int(value) if _is_number(value) else default


def _safe_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _safe_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _viewer_anomaly(value: Any) -> dict[str, Any]:
    """Return a display-only anomaly payload without noisy transcript-length flags."""
    anomaly = dict(_safe_dict(value))
    items = [
        dict(item)
        for item in _safe_list(anomaly.get("items"))
        if isinstance(item, dict) and str(item.get("id") or "") not in HIDDEN_ANOMALY_IDS
    ]
    if not anomaly and not items:
        return {}
    anomaly["items"] = items
    anomaly["is_anomalous"] = bool(items)
    anomaly["has_error"] = any(str(item.get("severity") or "").lower() == "error" for item in items)
    anomaly["has_api_error"] = bool(anomaly.get("has_api_error")) and bool(items)
    return anomaly


def _is_user_only_dialogue(events: list[dict[str, Any]]) -> bool:
    dialogue_events = [
        event
        for event in events
        if str(event.get("type") or "").lower() in {"message", "toolresult", "tool_result"}
    ]
    if not dialogue_events:
        return False
    return all(
        str(event.get("type") or "").lower() == "message"
        and str(_safe_dict(event.get("message")).get("role") or "").lower() == "user"
        for event in dialogue_events
    )


def _user_only_transcript_anomalies(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Flag a trajectory that reached the user prompt but never produced another turn."""
    if not _is_user_only_dialogue([_safe_dict(record.get("event")) for record in events]):
        return []
    return [{
        "id": "USER_ONLY_TRANSCRIPT",
        "severity": "error",
        "description": "Transcript contains only user messages — the model may have disconnected before responding.",
    }]


def _iso_from_mtime_ns(mtime_ns: int) -> str:
    return datetime.fromtimestamp(mtime_ns / 1_000_000_000, tz=timezone.utc).isoformat()


def _model_key(value: str) -> str:
    key = value.strip().lower()
    return key.removeprefix("custom/")


def _frontmatter_scalar(frontmatter: str, key: str) -> str | None:
    match = re.search(rf"(?m)^{re.escape(key)}:\s*(.*?)\s*$", frontmatter)
    if not match or not match.group(1):
        return None
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1]
    return value


def _task_sections(body: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = "Introduction"
    sections[current] = []
    for line in body.strip().splitlines():
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            current = match.group(1)
            sections.setdefault(current, [])
        else:
            sections[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items() if any(line.strip() for line in lines)}


def _task_labels(frontmatter: str) -> dict[str, Any]:
    match = re.search(r"(?m)^labels:[ \t]*\n(?P<body>(?:^[ \t]+[^\n]*(?:\n|$))*)", frontmatter)
    if not match:
        return {}
    body = match.group("body")
    labels: dict[str, Any] = {}
    complexity = re.search(r"(?m)^[ \t]+complexity:\s*(.*?)\s*$", body)
    if complexity:
        labels["complexity"] = complexity.group(1).strip(" '\"")
    scenario = re.search(r"(?m)^[ \t]+scenario:\s*(.*?)\s*$", body)
    if scenario:
        labels["scenario"] = scenario.group(1).strip(" '\"")
    modality_match = re.search(
        r"(?m)^[ \t]+modality:[ \t]*\n(?P<body>(?:^[ \t]+[ \t]+[^\n]*(?:\n|$))*)",
        body,
    )
    if modality_match:
        modality_type = re.search(r"(?m)^[ \t]+type:\s*(.*?)\s*$", modality_match.group("body"))
        if modality_type:
            labels["modality"] = modality_type.group(1).strip(" '\"")
    capabilities_match = re.search(
        r"(?m)^[ \t]+capabilities:[ \t]*\n(?P<items>(?:^[ \t]+-[ \t]+[^\n]*(?:\n|$))*)",
        body,
    )
    if capabilities_match:
        labels["capabilities"] = [
            item.strip().strip("'\"")
            for item in re.findall(r"(?m)^[ \t]+-[ \t]+(.*?)\s*$", capabilities_match.group("items"))
        ]
    return labels


class TaskCatalog:
    """Read-only index of task Markdown and its optional dataset assets."""

    FILENAME_RE = re.compile(r"^(T\d+)_([^_]+)_(.+)\.md$")

    def __init__(self, data_dir: Path | None) -> None:
        self.data_dir = data_dir.expanduser().resolve() if data_dir else None
        self.tasks_dir = self.data_dir / "tasks" if self.data_dir else None
        self.assets_dir = self.data_dir / "assets" if self.data_dir else None
        self._tasks: dict[str, TaskRecord] | None = None
        self._aliases: dict[str, TaskRecord] = {}

    def _safe_file(self, path: Path, root: Path) -> Path | None:
        try:
            resolved = path.resolve()
            resolved.relative_to(root.resolve())
        except (OSError, ValueError):
            return None
        return resolved if resolved.is_file() else None

    def _task_assets(self, task_path: Path, frontmatter: str) -> dict[str, Path]:
        if self.assets_dir is None or not self.assets_dir.is_dir():
            return {}
        paths: list[Path] = []
        task_asset_dir = self.assets_dir / task_path.stem
        if task_asset_dir.is_dir():
            paths.extend(path for path in task_asset_dir.rglob("*") if path.is_file())
        for source in re.findall(r"(?m)^\s*source:\s*(.*?)\s*$", frontmatter):
            source = source.strip().strip("'\"")
            if source.startswith("assets/"):
                paths.append(self.data_dir / source)  # type: ignore[operator]
        assets: dict[str, Path] = {}
        for path in paths:
            resolved = self._safe_file(path, self.assets_dir)
            if resolved is None:
                continue
            relative = resolved.relative_to(self.assets_dir).as_posix()
            assets[_stable_id("asset", f"{task_path.stem}\0{relative}")] = resolved
        return assets

    def _load(self) -> dict[str, TaskRecord]:
        if self._tasks is not None:
            return self._tasks
        records: dict[str, TaskRecord] = {}
        if self.tasks_dir is None or not self.tasks_dir.is_dir():
            self._tasks = records
            return records
        for task_path in sorted(self.tasks_dir.glob("*.md")):
            filename = self.FILENAME_RE.match(task_path.name)
            if not filename:
                continue
            safe_path = self._safe_file(task_path, self.tasks_dir)
            if safe_path is None:
                continue
            try:
                text = safe_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            match = re.match(r"\A---\s*\n(?P<frontmatter>.*?)\n---\s*\n?(?P<body>.*)\Z", text, re.DOTALL)
            if not match:
                continue
            frontmatter = match.group("frontmatter")
            frontmatter_id = _frontmatter_scalar(frontmatter, "id")
            if not frontmatter_id:
                continue
            pawbench_id, source_benchmark, source_name = filename.groups()
            sections = _task_sections(match.group("body"))
            metadata = {
                key: value
                for key in ("name", "category", "subcategory", "grading_type", "timeout_seconds", "input_modality", "external_dependency")
                if (value := _frontmatter_scalar(frontmatter, key)) is not None
            }
            weights_match = re.search(
                r"(?m)^grading_weights:[ \t]*\n(?P<body>(?:^[ \t]+[^\n]*(?:\n|$))*)",
                frontmatter,
            )
            if weights_match:
                metadata["grading_weights"] = {
                    key: value
                    for key, value in re.findall(
                        r"(?m)^[ \t]+([^:]+):\s*(.*?)\s*$",
                        weights_match.group("body"),
                    )
                }
            labels = _task_labels(frontmatter)
            assets = self._task_assets(safe_path, frontmatter)
            payload = {
                "status": "ok",
                "task_id": pawbench_id,
                "pawbench_id": pawbench_id,
                "source_benchmark": source_benchmark,
                "source_name": source_name,
                "source_task_id": frontmatter_id,
                "source_file": f"tasks/{safe_path.name}",
                "metadata": metadata,
                "labels": labels,
                "sections": sections,
                "assets": [
                    {
                        "asset_id": asset_id,
                        "name": path.name,
                        "path": path.relative_to(self.assets_dir).as_posix(),
                        "size": path.stat().st_size,
                        "content_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                    }
                    for asset_id, path in sorted(assets.items(), key=lambda item: item[1].as_posix())
                ],
            }
            record = TaskRecord(
                pawbench_id,
                source_benchmark,
                source_name,
                frontmatter_id,
                safe_path,
                payload,
                assets,
            )
            records[pawbench_id] = record
            for alias in record.match_keys:
                existing = self._aliases.get(alias)
                if existing is not None and existing.pawbench_id != pawbench_id:
                    raise ValueError(f"Ambiguous task alias {alias!r}: {existing.source_path.name}, {safe_path.name}")
                self._aliases[alias] = record
        self._tasks = records
        return records

    def match(self, task_id: str) -> TaskRecord | None:
        self._load()
        return self._aliases.get(task_id)

    def count(self) -> int:
        return len(self._load())

    def get(self, task_id: str) -> dict[str, Any]:
        record = self.match(task_id)
        if record is None:
            return {"status": "missing", "task_id": task_id, "assets": [], "sections": {}}
        return dict(record.payload)

    def get_asset(self, task_id: str, asset_id: str) -> Path:
        record = self.match(task_id)
        path = record.assets.get(asset_id) if record else None
        if path is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Unknown asset id")
        safe_path = self._safe_file(path, self.assets_dir) if self.assets_dir else None
        if safe_path is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Asset is unavailable")
        return safe_path


class ModelCatalog:
    """Small, explicit model-size index used only for Board positioning."""

    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve()
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Cannot read model metadata: {exc}") from exc
        raw_models = _safe_dict(payload).get("models")
        if not isinstance(raw_models, dict):
            raise ValueError("Model metadata must contain a models object")
        self._models = {
            _model_key(str(model)): dict(metadata)
            for model, metadata in raw_models.items()
            if isinstance(metadata, dict)
        }

    def get(self, model: str) -> dict[str, Any]:
        metadata = dict(self._models.get(_model_key(model), {}))
        params = metadata.get("params_b")
        if not _is_number(params) or params <= 0:
            return {
                "display_name": model.removeprefix("custom/"),
                "params_b": None,
                "active_params_b": None,
                "size_label": "Unknown",
                "size_status": "unknown",
                "region": "unknown",
            }
        metadata.setdefault("display_name", model.removeprefix("custom/"))
        metadata.setdefault("active_params_b", None)
        metadata.setdefault("size_label", f"{params:g}B")
        metadata.setdefault("size_status", "declared")
        metadata["region"] = "small" if params <= 40 else "large"
        return metadata


class SubmissionStore:
    """Read-only, cached scanner for published leaderboard submissions."""

    def __init__(self, submissions_dir: Path) -> None:
        self.submissions_dir = submissions_dir.expanduser().resolve()
        self._lock = threading.RLock()
        self._signature: tuple[tuple[str, int, int], ...] | None = None
        self._points: list[dict[str, Any]] = []
        self._warnings: list[dict[str, str]] = []

    def _candidate_paths(self) -> list[Path]:
        if not self.submissions_dir.is_dir():
            return []
        candidates: list[Path] = []
        for path in self.submissions_dir.rglob("*.json"):
            if path.name.startswith(".") or path.name.endswith(".tmp"):
                continue
            try:
                resolved = path.resolve()
                resolved.relative_to(self.submissions_dir)
            except (OSError, ValueError):
                continue
            if resolved.is_file():
                candidates.append(path)
        return sorted(candidates)

    def refresh(self, *, force: bool = False) -> None:
        with self._lock:
            candidates = self._candidate_paths()
            signature: list[tuple[str, int, int]] = []
            for path in candidates:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                signature.append((path.relative_to(self.submissions_dir).as_posix(), stat.st_mtime_ns, stat.st_size))
            frozen_signature = tuple(signature)
            if not force and frozen_signature == self._signature:
                return

            warnings: list[dict[str, str]] = []
            selected: dict[tuple[str, str], tuple[tuple[str, int, str], dict[str, Any]]] = {}
            if not self.submissions_dir.is_dir():
                warnings.append({"path": str(self.submissions_dir), "message": "Submissions directory is unavailable"})
            for path in candidates:
                relative = path.relative_to(self.submissions_dir).as_posix()
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    stat = path.stat()
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    warnings.append({"path": relative, "message": f"Cannot parse submission JSON: {exc}"})
                    continue
                if not isinstance(payload, dict):
                    warnings.append({"path": relative, "message": "Submission JSON is not an object"})
                    continue
                model = payload.get("model")
                harness = payload.get("harness")
                overall = payload.get("overall")
                if not isinstance(model, str) or not isinstance(harness, str) or not _is_number(overall):
                    warnings.append({"path": relative, "message": "Submission requires model, harness, and numeric overall"})
                    continue
                by_complexity = _safe_dict(payload.get("by_complexity"))
                tasks_total = _integer(payload.get("tasks_total"))
                tasks_completed = _integer(payload.get("tasks"))
                updated = str(payload.get("updated") or _iso_from_mtime_ns(stat.st_mtime_ns))
                point = {
                    "point_id": _stable_id("board-submission", relative),
                    "source": "submission",
                    "model": model,
                    "harness": harness,
                    "run": str(payload.get("run") or path.stem),
                    "run_id": None,
                    "scores": {
                        "overall": float(overall),
                        "L1": float(by_complexity["L1"]) if _is_number(by_complexity.get("L1")) else None,
                        "L2": float(by_complexity["L2"]) if _is_number(by_complexity.get("L2")) else None,
                        "L3": float(by_complexity["L3"]) if _is_number(by_complexity.get("L3")) else None,
                    },
                    "tasks_completed": tasks_completed,
                    "tasks_total": tasks_total,
                    "tasks_errored": _integer(payload.get("tasks_errored")),
                    "tasks_missing": _integer(payload.get("tasks_missing")),
                    "partial": tasks_total > 0 and tasks_completed < tasks_total,
                    "updated_at": updated,
                }
                key = (_model_key(model), harness.lower())
                sort_key = (updated, stat.st_mtime_ns, relative)
                if key not in selected or sort_key > selected[key][0]:
                    selected[key] = (sort_key, point)

            self._points = [item[1] for item in selected.values()]
            self._warnings = warnings
            self._signature = frozen_signature

    def list_points(self) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        self.refresh()
        with self._lock:
            return [dict(point) for point in self._points], list(self._warnings)


class ResultsStore:
    """Thread-safe scanner and read-only access layer for PawBench results."""

    def __init__(
        self,
        results_dir: Path,
        data_dir: Path | None = None,
        submissions_dir: Path | None = None,
        model_metadata_path: Path | None = None,
    ) -> None:
        self.results_dir = results_dir.expanduser().resolve()
        if not self.results_dir.is_dir():
            raise ValueError(f"Results directory does not exist: {self.results_dir}")
        self._lock = threading.RLock()
        self._signature: tuple[tuple[str, int, int], ...] | None = None
        self._runs: dict[str, RunRecord] = {}
        self._warnings: list[dict[str, str]] = []
        self.task_catalog = TaskCatalog(data_dir)
        metadata_path = model_metadata_path or Path(__file__).with_name("model_metadata.json")
        self.model_catalog = ModelCatalog(metadata_path)
        self.submission_store = SubmissionStore(submissions_dir) if submissions_dir else None

    def _candidate_paths(self) -> list[Path]:
        candidates: list[Path] = []
        for path in self.results_dir.rglob("*.json"):
            relative = path.relative_to(self.results_dir)
            if any(part in EXCLUDED_RESULT_DIRS for part in relative.parts[:-1]):
                continue
            if path.name.startswith(".") or path.name.endswith(".tmp"):
                continue
            try:
                path.resolve().relative_to(self.results_dir)
            except (OSError, ValueError):
                # A symlinked result must never make the viewer read outside
                # the configured root.
                continue
            candidates.append(path)
        return sorted(candidates)

    def _current_signature(self, candidates: list[Path]) -> tuple[tuple[str, int, int], ...]:
        signature: list[tuple[str, int, int]] = []
        for path in candidates:
            try:
                stat = path.stat()
            except OSError:
                continue
            signature.append((path.relative_to(self.results_dir).as_posix(), stat.st_mtime_ns, stat.st_size))
        return tuple(signature)

    @staticmethod
    def _looks_like_result(payload: Any) -> bool:
        return (
            isinstance(payload, dict)
            and isinstance(payload.get("benchmark"), str)
            and isinstance(payload.get("summary"), dict)
            and isinstance(payload.get("results"), list)
        )

    @staticmethod
    def _looks_intended_as_result(path: Path) -> bool:
        return (path.parent / "transcripts").is_dir() or (
            path.stem.isdigit() and len(path.stem) >= 8
        )

    def refresh(self, *, force: bool = False) -> None:
        with self._lock:
            candidates = self._candidate_paths()
            signature = self._current_signature(candidates)
            if not force and signature == self._signature:
                return

            runs: dict[str, RunRecord] = {}
            warnings: list[dict[str, str]] = []
            for path in candidates:
                relative = path.relative_to(self.results_dir).as_posix()
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    if self._looks_intended_as_result(path):
                        warnings.append({"path": relative, "message": f"Cannot parse result JSON: {exc}"})
                    continue
                if not self._looks_like_result(payload):
                    continue

                stat = path.stat()
                run_id = _stable_id("run", relative)
                parts = path.relative_to(self.results_dir).parts
                run_name = parts[0] if len(parts) > 1 else path.stem
                harness = path.parent.name
                model = str(payload.get("model") or (parts[-3] if len(parts) >= 3 else "unknown"))
                benchmark = str(payload.get("benchmark") or "pawbench")
                occurrences: Counter[str] = Counter()
                trials: list[TrialRecord] = []
                for raw_result in payload["results"]:
                    if not isinstance(raw_result, dict):
                        continue
                    source_task_id = str(raw_result.get("task_id") or "unknown")
                    task = self.task_catalog.match(source_task_id)
                    task_id = task.pawbench_id if task else source_task_id
                    occurrences[task_id] += 1
                    run_index = occurrences[task_id]
                    # Keep opaque trial links stable while presenting the
                    # canonical PawBench ID everywhere else.
                    trial_key = f"{run_id}\0{source_task_id}\0{run_index}"
                    dataset_name = _safe_dict(task.payload.get("metadata")).get("name") if task else None
                    task_name = str(dataset_name or raw_result.get("task_name") or source_task_id)
                    trials.append(
                        TrialRecord(
                            trial_id=_stable_id("trial", trial_key),
                            task_id=task_id,
                            source_task_id=source_task_id,
                            task_name=task_name,
                            run_index=run_index,
                            result=raw_result,
                            task=task,
                        )
                    )
                runs[run_id] = RunRecord(
                    run_id=run_id,
                    result_path=path,
                    relative_path=relative,
                    payload=payload,
                    run_name=run_name,
                    harness=harness,
                    model=model,
                    benchmark=benchmark,
                    trials=tuple(trials),
                    mtime_ns=stat.st_mtime_ns,
                )

            self._runs = runs
            self._warnings = warnings
            self._signature = signature

    def _get_run(self, run_id: str) -> RunRecord:
        self.refresh()
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            raise ApiError(HTTPStatus.NOT_FOUND, f"Unknown run id: {run_id}")
        return run

    @staticmethod
    def _task_label_slices(run: RunRecord) -> dict[str, dict[str, dict[str, Any]]]:
        """Aggregate result scores using labels from the canonical task catalog."""
        trials_by_task: dict[str, list[TrialRecord]] = defaultdict(list)
        for trial in run.trials:
            if trial.task:
                trials_by_task[trial.task_id].append(trial)

        grouped: dict[str, dict[str, list[tuple[float, bool]]]] = {
            "complexity": defaultdict(list),
            "capabilities": defaultdict(list),
            "scenario": defaultdict(list),
            "modality": defaultdict(list),
        }
        for trials in trials_by_task.values():
            scores = [_number(trial.result.get("score")) for trial in trials]
            score = sum(scores) / len(scores)
            passed = all(bool(trial.result.get("passed")) for trial in trials)
            task = trials[0].task
            if task is None:  # guarded when building trials_by_task
                continue
            labels = _safe_dict(task.payload.get("labels"))
            complexity = labels.get("complexity")
            if complexity:
                grouped["complexity"][str(complexity)].append((score, passed))
            scenario = labels.get("scenario")
            if scenario:
                scenario_group = str(scenario).split("/", 1)[0].strip()
                if scenario_group:
                    grouped["scenario"][scenario_group].append((score, passed))
            modality = labels.get("modality")
            if modality:
                grouped["modality"][str(modality)].append((score, passed))
            for capability in _safe_list(labels.get("capabilities")):
                grouped["capabilities"][str(capability)].append((score, passed))

        return {
            dimension: {
                label: {
                    "total": len(values),
                    "passed": sum(passed for _, passed in values),
                    "pass_rate": sum(passed for _, passed in values) / len(values),
                    "avg_score": sum(score for score, _ in values) / len(values),
                }
                for label, values in sorted(labels.items())
            }
            for dimension, labels in grouped.items()
        }

    def _summary_for_run(
        self,
        run: RunRecord,
        *,
        include_transcript_status: bool = False,
    ) -> dict[str, Any]:
        summary = _safe_dict(run.payload.get("summary"))
        errors = _safe_dict(summary.get("errors"))
        usage = _safe_dict(summary.get("total_usage"))
        return {
            "run_id": run.run_id,
            "name": run.run_name,
            "relative_path": run.relative_path,
            "benchmark": run.benchmark,
            "model": run.model,
            "harness": run.harness,
            "timestamp": run.payload.get("timestamp"),
            "updated_at": _iso_from_mtime_ns(run.mtime_ns),
            "total_runs": _integer(summary.get("total_runs"), len(run.trials)),
            "tasks_completed": _integer(summary.get("tasks_completed"), len({t.task_id for t in run.trials})),
            "passed": _integer(summary.get("passed")),
            "pass_rate": _number(summary.get("pass_rate")),
            "avg_score": _number(summary.get("avg_score")),
            "runs_per_task": max(1, _integer(summary.get("runs_per_task"), 1)),
            "total_time": _number(summary.get("total_time")),
            "avg_execution_time": _number(summary.get("avg_execution_time")),
            "errors": {
                "total": _integer(errors.get("total")),
                "timed_out": _integer(errors.get("timed_out")),
                "failed": _integer(errors.get("failed")),
            },
            "usage": {
                "prompt_tokens": _integer(usage.get("prompt_tokens")),
                "completion_tokens": _integer(usage.get("completion_tokens")),
                "total_tokens": _integer(usage.get("total_tokens")),
            },
            "by_label": self._task_label_slices(run),
            "label_source": "viewer_task_catalog",
            "has_user_only_transcript": (
                self._has_user_only_transcript(run) if include_transcript_status else False
            ),
        }

    def _trial_payload(
        self,
        trial: TrialRecord,
        viewer_anomalies: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        data = dict(trial.result)
        anomaly = _viewer_anomaly(data.get("anomaly"))
        if viewer_anomalies:
            anomaly = dict(anomaly)
            anomaly["items"] = [*_safe_list(anomaly.get("items")), *viewer_anomalies]
            anomaly["is_anomalous"] = True
            anomaly["has_error"] = any(
                str(item.get("severity") or "").lower() == "error"
                for item in anomaly["items"]
            )
        data["anomaly"] = anomaly
        if trial.task:
            task = trial.task.payload
            labels = dict(_safe_dict(data.get("labels")))
            labels.update(_safe_dict(task.get("labels")))
            data["labels"] = labels
            data["task_definition_available"] = True
            data["asset_count"] = len(_safe_list(task.get("assets")))
            data["source_benchmark"] = trial.task.source_benchmark
            data["source_name"] = trial.task.source_name
        else:
            data["task_definition_available"] = False
            data["asset_count"] = 0
        data.update(
            {
                "trial_id": trial.trial_id,
                "task_id": trial.task_id,
                "source_task_id": trial.source_task_id,
                "task_name": trial.task_name,
                "run_index": trial.run_index,
            }
        )
        return data

    def get_task(self, run_id: str, trial_id: str) -> dict[str, Any]:
        run = self._get_run(run_id)
        trial = self._get_trial(run, trial_id)
        return self.task_catalog.get(trial.task_id)

    def get_task_asset(self, run_id: str, trial_id: str, asset_id: str) -> Path:
        run = self._get_run(run_id)
        trial = self._get_trial(run, trial_id)
        return self.task_catalog.get_asset(trial.task_id, asset_id)

    def list_runs(self) -> dict[str, Any]:
        self.refresh()
        with self._lock:
            records = list(self._runs.values())
            warnings = list(self._warnings)
        records.sort(
            key=lambda run: (str(run.payload.get("timestamp") or ""), run.mtime_ns, run.relative_path),
            reverse=True,
        )
        return {
            "results_dir": str(self.results_dir),
            "runs": [
                self._summary_for_run(run, include_transcript_status=True)
                for run in records
            ],
            "warnings": warnings,
            "refreshed_at": datetime.now(tz=timezone.utc).isoformat(),
        }

    def get_run_detail(self, run_id: str) -> dict[str, Any]:
        run = self._get_run(run_id)
        detail = self._summary_for_run(run)
        detail["summary"] = _safe_dict(run.payload.get("summary"))
        detail["task_stats"] = _safe_dict(run.payload.get("task_stats"))
        detail["trials"] = [
            self._trial_payload(trial, self._user_only_anomalies_for_trial(run, trial))
            for trial in run.trials
        ]
        return detail

    def _local_board_data(
        self,
        run: RunRecord,
    ) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
        warnings: list[dict[str, str]] = []
        scores_by_task: dict[str, list[float]] = defaultdict(list)
        tokens_by_task: dict[str, list[int]] = defaultdict(list)
        assistant_turns_by_task: dict[str, list[int]] = defaultdict(list)
        missing_turns = 0
        usage_estimated_by_task: dict[str, bool] = defaultdict(bool)
        tasks: dict[str, TaskRecord] = {}
        unmatched: set[str] = set()
        invalid_scores = 0
        for trial in run.trials:
            if trial.task is None:
                unmatched.add(trial.source_task_id)
                continue
            score = trial.result.get("score")
            if not _is_number(score):
                invalid_scores += 1
                continue
            scores_by_task[trial.task_id].append(float(score))
            usage = _safe_dict(trial.result.get("usage"))
            total_tokens = usage.get("total_tokens")
            if not _is_number(total_tokens):
                prompt = usage.get("prompt_tokens")
                completion = usage.get("completion_tokens")
                if _is_number(prompt) or _is_number(completion):
                    total_tokens = _integer(prompt) + _integer(completion)
            if _is_number(total_tokens) and total_tokens >= 0:
                tokens_by_task[trial.task_id].append(int(total_tokens))
                usage_estimated_by_task[trial.task_id] |= bool(usage.get("estimated"))
            transcript_path = self._transcript_path(run, trial)
            if transcript_path is not None:
                try:
                    with transcript_path.open("r", encoding="utf-8") as handle:
                        assistant_turns = 0
                        for line in handle:
                            if not line.strip():
                                continue
                            event = json.loads(line)
                            if isinstance(event, dict) and event.get("type") == "message" and _safe_dict(event.get("message")).get("role") == "assistant":
                                assistant_turns += 1
                    assistant_turns_by_task[trial.task_id].append(assistant_turns)
                except (OSError, UnicodeError, json.JSONDecodeError):
                    missing_turns += 1
            else:
                missing_turns += 1
            tasks[trial.task_id] = trial.task

        task_scores = {
            task_id: sum(scores) / len(scores)
            for task_id, scores in scores_by_task.items()
            if scores
        }
        if not task_scores:
            warnings.append({"path": run.relative_path, "message": "No canonical tasks with numeric scores for Board"})
            return None, warnings
        if unmatched:
            warnings.append({
                "path": run.relative_path,
                "message": f"Board excluded {len(unmatched)} task id(s) not found in the canonical task catalog",
            })
        if invalid_scores:
            warnings.append({
                "path": run.relative_path,
                "message": f"Board excluded {invalid_scores} trial(s) without a numeric score",
            })

        complexity_scores: dict[str, list[float]] = defaultdict(list)
        for task_id, score in task_scores.items():
            complexity = _safe_dict(tasks[task_id].payload.get("labels")).get("complexity")
            if complexity:
                complexity_scores[str(complexity)].append(score)
        by_complexity = {
            label: sum(scores) / len(scores)
            for label, scores in complexity_scores.items()
            if scores
        }
        summary = _safe_dict(run.payload.get("summary"))
        errors = _safe_dict(summary.get("errors"))
        tasks_total = self.task_catalog.count()
        tasks_completed = len(task_scores)
        point = {
            "point_id": _stable_id("board-local", run.relative_path),
            "source": "local",
            "model": run.model,
            "harness": run.harness,
            "run": run.run_name,
            "run_id": run.run_id,
            "scores": {
                "overall": sum(task_scores.values()) / len(task_scores),
                "L1": by_complexity.get("L1"),
                "L2": by_complexity.get("L2"),
                "L3": by_complexity.get("L3"),
            },
            "tasks_completed": tasks_completed,
            "tasks_total": tasks_total,
            "tasks_errored": _integer(errors.get("total")),
            "tasks_missing": max(0, tasks_total - tasks_completed),
            "partial": tasks_total > 0 and tasks_completed < tasks_total,
            "updated_at": _iso_from_mtime_ns(run.mtime_ns),
        }
        metric_tasks: dict[str, list[tuple[float, float]]] = defaultdict(list)
        turn_metric_tasks: dict[str, list[tuple[float, float]]] = defaultdict(list)
        usage_estimated: dict[str, bool] = defaultdict(bool)
        missing_usage = 0
        for task_id, score in task_scores.items():
            token_values = tokens_by_task.get(task_id, [])
            if not token_values:
                missing_usage += 1
                continue
            average_tokens = sum(token_values) / len(token_values)
            metric_tasks["overall"].append((score, average_tokens))
            usage_estimated["overall"] |= usage_estimated_by_task[task_id]
            complexity = _safe_dict(tasks[task_id].payload.get("labels")).get("complexity")
            if complexity:
                label = str(complexity)
                metric_tasks[label].append((score, average_tokens))
                usage_estimated[label] |= usage_estimated_by_task[task_id]
            turn_values = assistant_turns_by_task.get(task_id, [])
            if turn_values:
                average_turns = sum(turn_values) / len(turn_values)
                turn_metric_tasks["overall"].append((score, average_turns))
                if complexity:
                    turn_metric_tasks[str(complexity)].append((score, average_turns))
        point["token_metrics"] = {
            label: {
                "score": sum(score for score, _ in values) / len(values),
                "tokens_per_task": sum(tokens for _, tokens in values) / len(values),
                "tasks": len(values),
                "usage_estimated": usage_estimated[label],
            }
            for label, values in metric_tasks.items()
            if values
        }
        point["turn_metrics"] = {
            label: {
                "score": sum(score for score, _ in values) / len(values),
                "assistant_turns_per_task": sum(turns for _, turns in values) / len(values),
                "tasks": len(values),
            }
            for label, values in turn_metric_tasks.items()
            if values
        }
        if missing_usage:
            warnings.append({
                "path": run.relative_path,
                "message": f"Token chart excluded {missing_usage} task(s) without token usage",
            })
        if missing_turns:
            warnings.append({
                "path": run.relative_path,
                "message": f"Turns chart excluded {missing_turns} trial(s) without a readable transcript",
            })
        return point, warnings

    def board(self) -> dict[str, Any]:
        self.refresh()
        with self._lock:
            records = list(self._runs.values())
            warnings = list(self._warnings)

        selected_runs: dict[tuple[str, str], RunRecord] = {}
        for run in records:
            key = (_model_key(run.model), run.harness.lower())
            current = selected_runs.get(key)
            sort_key = (str(run.payload.get("timestamp") or ""), run.mtime_ns, run.relative_path)
            if current is None:
                selected_runs[key] = run
                continue
            current_key = (str(current.payload.get("timestamp") or ""), current.mtime_ns, current.relative_path)
            if sort_key > current_key:
                selected_runs[key] = run

        points: list[dict[str, Any]] = []
        for run in selected_runs.values():
            point, point_warnings = self._local_board_data(run)
            warnings.extend(point_warnings)
            if point:
                points.append(point)
        if self.submission_store:
            submission_points, submission_warnings = self.submission_store.list_points()
            points.extend(submission_points)
            warnings.extend(submission_warnings)

        unknown_models: set[str] = set()
        for point in points:
            size = self.model_catalog.get(str(point["model"]))
            point["display_name"] = size["display_name"]
            point["size"] = size
            if size["region"] == "unknown":
                unknown_models.add(str(point["model"]))
        for model in sorted(unknown_models):
            warnings.append({"path": "model_metadata.json", "message": f"Unknown model size: {model}"})

        region_order = {"small": 0, "large": 1, "unknown": 2}
        points.sort(key=lambda point: (
            region_order.get(_safe_dict(point.get("size")).get("region"), 2),
            _number(_safe_dict(point.get("size")).get("params_b"), math.inf),
            str(point.get("display_name") or point.get("model")).lower(),
            str(point.get("harness")).lower(),
            str(point.get("source")),
        ))
        return {
            "points": points,
            "filters": {
                "harnesses": sorted({str(point["harness"]) for point in points}),
                "sources": sorted({str(point["source"]) for point in points}),
                "metrics": ["overall", "L1", "L2", "L3"],
            },
            "warnings": warnings,
            "refreshed_at": datetime.now(tz=timezone.utc).isoformat(),
        }

    def _get_trial(self, run: RunRecord, trial_id: str) -> TrialRecord:
        for trial in run.trials:
            if trial.trial_id == trial_id:
                return trial
        raise ApiError(HTTPStatus.NOT_FOUND, f"Unknown trial id for run: {trial_id}")

    def _transcript_path(self, run: RunRecord, trial: TrialRecord) -> Path | None:
        transcript_dir = (run.result_path.parent / "transcripts").resolve()
        if not transcript_dir.is_dir():
            return None

        declared_runs = max(1, _integer(_safe_dict(run.payload.get("summary")).get("runs_per_task"), 1))
        transcript_keys = [trial.source_task_id, *(trial.task.match_keys if trial.task else ())]
        names: list[str] = []
        for key in dict.fromkeys(transcript_keys):
            if declared_runs > 1 or trial.run_index > 1:
                names.append(f"{key}_run{trial.run_index}.jsonl")
            names.append(f"{key}.jsonl")
            if declared_runs == 1 and trial.run_index == 1:
                names.append(f"{key}_run1.jsonl")

        for name in dict.fromkeys(names):
            candidate = transcript_dir / name
            try:
                resolved = candidate.resolve()
                resolved.relative_to(transcript_dir)
            except (OSError, ValueError):
                continue
            if resolved.parent != transcript_dir or not resolved.is_file():
                continue
            return resolved
        return None

    def _user_only_anomalies_for_trial(
        self,
        run: RunRecord,
        trial: TrialRecord,
    ) -> list[dict[str, str]]:
        """Read only enough transcript data to surface this viewer-only run-list flag."""
        path = self._transcript_path(run, trial)
        if path is None:
            return []
        events: list[dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        return []
                    if not isinstance(event, dict):
                        return []
                    event_type = str(event.get("type") or "").lower()
                    if event_type not in {"message", "toolresult", "tool_result"}:
                        continue
                    events.append(event)
                    if not _is_user_only_dialogue(events):
                        return []
        except (OSError, UnicodeError):
            return []
        return _user_only_transcript_anomalies([{"event": event} for event in events])

    def _has_user_only_transcript(self, run: RunRecord) -> bool:
        """Return whether any trial transcript stopped after the user prompt.

        This is intentionally derived at read time: result files remain untouched,
        and the per-trial reader stops as soon as it observes an assistant turn.
        """
        return any(
            self._user_only_anomalies_for_trial(run, trial)
            for trial in run.trials
        )

    def get_transcript(self, run_id: str, trial_id: str) -> dict[str, Any]:
        run = self._get_run(run_id)
        trial = self._get_trial(run, trial_id)
        path = self._transcript_path(run, trial)
        if path is None:
            return {
                "status": "missing",
                "trial_id": trial.trial_id,
                "task_id": trial.task_id,
                "source_task_id": trial.source_task_id,
                "run_index": trial.run_index,
                "events": [],
                "errors": [],
            }

        events: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, start=1):
                    if not line.strip():
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError as exc:
                        errors.append(
                            {
                                "line": line_number,
                                "message": str(exc),
                                "raw": line.rstrip("\n")[:2000],
                            }
                        )
                        continue
                    if isinstance(event, dict):
                        events.append({"line": line_number, "event": event})
                    else:
                        errors.append(
                            {
                                "line": line_number,
                                "message": "JSONL event is not an object",
                                "raw": json.dumps(event, ensure_ascii=False)[:2000],
                            }
                        )
        except (OSError, UnicodeError) as exc:
            raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, f"Cannot read transcript: {exc}") from exc

        payload = {
            "status": "malformed" if errors else "ok",
            "trial_id": trial.trial_id,
            "task_id": trial.task_id,
            "source_task_id": trial.source_task_id,
            "task_name": trial.task_name,
            "run_index": trial.run_index,
            "event_count": len(events),
            "events": events,
            "errors": errors,
        }
        viewer_anomalies = _user_only_transcript_anomalies(events)
        if viewer_anomalies:
            payload["viewer_anomalies"] = viewer_anomalies
        return payload

    @staticmethod
    def _aggregate_trials(trials: list[TrialRecord]) -> dict[str, Any]:
        scores = [_number(t.result.get("score")) for t in trials]
        times = [_number(t.result.get("execution_time")) for t in trials]
        prompt = [_integer(_safe_dict(t.result.get("usage")).get("prompt_tokens")) for t in trials]
        completion = [_integer(_safe_dict(t.result.get("usage")).get("completion_tokens")) for t in trials]
        statuses = Counter(str(t.result.get("status") or "unknown") for t in trials)
        anomaly_ids = sorted(
            {
                str(item.get("id"))
                for trial in trials
                for item in _safe_list(_viewer_anomaly(trial.result.get("anomaly")).get("items"))
                if isinstance(item, dict) and item.get("id")
            }
        )
        return {
            "task_id": trials[0].task_id,
            "task_name": trials[0].task_name,
            "n_trials": len(trials),
            "score": sum(scores) / len(scores) if scores else 0.0,
            "score_min": min(scores) if scores else 0.0,
            "score_max": max(scores) if scores else 0.0,
            "passed": sum(bool(t.result.get("passed")) for t in trials),
            "execution_time": sum(times) / len(times) if times else 0.0,
            "prompt_tokens": sum(prompt) / len(prompt) if prompt else 0.0,
            "completion_tokens": sum(completion) / len(completion) if completion else 0.0,
            "statuses": dict(statuses),
            "anomaly_ids": anomaly_ids,
            "trials": [
                {
                    "trial_id": trial.trial_id,
                    "run_index": trial.run_index,
                    "score": _number(trial.result.get("score")),
                    "passed": bool(trial.result.get("passed")),
                    "status": str(trial.result.get("status") or "unknown"),
                }
                for trial in trials
            ],
        }

    def compare(self, run_ids: list[str]) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(run_ids))
        if len(unique_ids) < 2:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Select at least two distinct run ids")
        runs = [self._get_run(run_id) for run_id in unique_ids]
        by_task: dict[str, dict[str, Any]] = defaultdict(dict)
        task_names: dict[str, str] = {}
        for run in runs:
            grouped: dict[str, list[TrialRecord]] = defaultdict(list)
            for trial in run.trials:
                grouped[trial.task_id].append(trial)
                task_names.setdefault(trial.task_id, trial.task_name)
            for task_id, trials in grouped.items():
                by_task[task_id][run.run_id] = self._aggregate_trials(trials)

        rows = [
            {
                "task_id": task_id,
                "task_name": task_names.get(task_id, task_id),
                "runs": {run.run_id: by_task[task_id].get(run.run_id) for run in runs},
            }
            for task_id in sorted(by_task, key=lambda value: (task_names.get(value, value).lower(), value))
        ]
        return {
            "runs": [self._summary_for_run(run) for run in runs],
            "rows": rows,
        }


class ViewerRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler; ``store`` and ``static_dir`` are set by the factory."""

    store: ResultsStore
    static_dir: Path
    server_version = "PawBenchViewer/1.0"

    def log_message(self, format: str, *args: object) -> None:
        print(f"[{self.log_date_time_string()}] {format % args}")

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        *,
        head_only: bool = False,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status.value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; img-src 'self' data:; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_json(self, status: HTTPStatus, payload: Any, *, head_only: bool = False) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", head_only=head_only)

    def _serve_static(self, path: str, *, head_only: bool) -> None:
        filename = STATIC_FILES.get(path)
        if filename is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Page not found")
        file_path = self.static_dir / filename
        if not file_path.is_file():
            raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, f"Static file missing: {filename}")
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript"}:
            content_type += "; charset=utf-8"
        self._send_bytes(
            HTTPStatus.OK,
            file_path.read_bytes(),
            content_type,
            head_only=head_only,
            cache_control="no-cache",
        )

    def _serve_asset(self, parts: list[str], *, head_only: bool) -> None:
        path = self.store.get_task_asset(parts[2], parts[4], parts[6])
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self._send_bytes(
            HTTPStatus.OK,
            path.read_bytes(),
            content_type,
            head_only=head_only,
            cache_control="no-cache",
        )

    def _route_api(self, path: str, query: dict[str, list[str]]) -> Any:
        parts = [unquote(part) for part in path.split("/") if part]
        if parts == ["api", "board"]:
            return self.store.board()
        if parts == ["api", "runs"]:
            return self.store.list_runs()
        if len(parts) == 3 and parts[:2] == ["api", "runs"]:
            return self.store.get_run_detail(parts[2])
        if (
            len(parts) == 6
            and parts[:2] == ["api", "runs"]
            and parts[3] == "trials"
            and parts[5] == "transcript"
        ):
            return self.store.get_transcript(parts[2], parts[4])
        if (
            len(parts) == 6
            and parts[:2] == ["api", "runs"]
            and parts[3] == "trials"
            and parts[5] == "task"
        ):
            return self.store.get_task(parts[2], parts[4])
        if parts == ["api", "compare"]:
            return self.store.compare(query.get("run", []))
        raise ApiError(HTTPStatus.NOT_FOUND, "API endpoint not found")

    def _handle(self, *, head_only: bool = False) -> None:
        split = urlsplit(self.path)
        try:
            if split.path.startswith("/api/"):
                parts = [unquote(part) for part in split.path.split("/") if part]
                if (
                    len(parts) == 7
                    and parts[:2] == ["api", "runs"]
                    and parts[3] == "trials"
                    and parts[5] == "assets"
                ):
                    self._serve_asset(parts, head_only=head_only)
                else:
                    payload = self._route_api(split.path, parse_qs(split.query, keep_blank_values=False))
                    self._send_json(HTTPStatus.OK, payload, head_only=head_only)
            else:
                self._serve_static(split.path, head_only=head_only)
        except ApiError as exc:
            self._send_json(exc.status, {"error": exc.message}, head_only=head_only)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # pragma: no cover - last-resort HTTP boundary
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"Internal server error: {exc}"},
                head_only=head_only,
            )

    def do_GET(self) -> None:  # noqa: N802
        self._handle()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle(head_only=True)

    def _method_not_allowed(self) -> None:
        body = json.dumps({"error": "Method not allowed"}).encode("utf-8")
        self.send_response(HTTPStatus.METHOD_NOT_ALLOWED.value)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = _method_not_allowed
    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed


def make_handler(store: ResultsStore, static_dir: Path) -> type[ViewerRequestHandler]:
    class BoundViewerRequestHandler(ViewerRequestHandler):
        pass

    BoundViewerRequestHandler.store = store
    BoundViewerRequestHandler.static_dir = static_dir
    return BoundViewerRequestHandler


def create_server(
    results_dir: Path,
    host: str,
    port: int,
    data_dir: Path | None = None,
    submissions_dir: Path | None = None,
) -> ThreadingHTTPServer:
    store = ResultsStore(results_dir, data_dir, submissions_dir)
    store.refresh(force=True)
    if store.submission_store:
        store.submission_store.refresh(force=True)
    static_dir = Path(__file__).resolve().parent
    return ThreadingHTTPServer((host, port), make_handler(store, static_dir))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Browse PawBench result files without modifying them.")
    parser.add_argument("--results-dir", type=Path, default=repo_root / "results")
    parser.add_argument("--data-dir", type=Path, default=repo_root / "data" / "pawbench-v1.0")
    parser.add_argument("--submissions-dir", type=Path, default=repo_root / "submissions")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        server = create_server(args.results_dir, args.host, args.port, args.data_dir, args.submissions_dir)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}")
        return 2
    print(f"PawBench Viewer: http://{args.host}:{server.server_port}")
    print(f"Results (read-only): {Path(args.results_dir).expanduser().resolve()}")
    print(f"Tasks (read-only): {Path(args.data_dir).expanduser().resolve()}")
    print(f"Submissions (read-only): {Path(args.submissions_dir).expanduser().resolve()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping viewer.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
