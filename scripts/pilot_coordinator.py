#!/usr/bin/env python3
"""Dependency-aware Localise pilot coordinator.

`dry-run` inspects real repository inputs and gates without invoking agents.
`run` invokes real Codex CLI agents in isolated Git worktrees and requires an
explicit provider-usage opt-in. Production, destructive, and paid actions have
separate owner-approval gates and are never part of the default run.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "pilot" / "agents.json"
STATE_ROOT = Path(os.environ.get("PILOT_STATE_DIR", ROOT / ".pilot" / "runs"))
PROTECTED = {
    "production_database_write",
    "destructive_operation",
    "paid_provider",
    "final_production_deployment",
}
AGENT_INPUT_PROTOCOL_VERSION = "hyderabad-sqlite-snapshot-v4"
TASK_HANDOFF_PROTOCOL_VERSION = "evidence-handoff-v2"
INITIAL_HYDERABAD_BATCH_SIZE = 10
GIT_WRITE_LOCK = threading.RLock()


@dataclass(frozen=True)
class Task:
    id: str
    name: str
    depends_on: tuple[str, ...]
    scope: str
    skills: tuple[str, ...]
    approval: str | None


def load_config(path: Path = CONFIG) -> tuple[dict[str, Any], list[Task]]:
    config = json.loads(path.read_text(encoding="utf-8"))
    if type(config.get("max_parallel")) is not int or not 1 <= config["max_parallel"] <= 16:
        raise ValueError("max_parallel must be an integer between 1 and 16")
    if type(config.get("max_repair_attempts")) is not int or not 0 <= config["max_repair_attempts"] <= 5:
        raise ValueError("max_repair_attempts must be an integer between 0 and 5")
    backoffs = config.get("retry_backoff_seconds")
    if not isinstance(backoffs, list) or not backoffs or any(not isinstance(value, (int, float)) or value < 0 for value in backoffs):
        raise ValueError("retry_backoff_seconds must be a non-empty list of non-negative numbers")
    tasks = [
        Task(
            id=item["id"],
            name=item["name"],
            depends_on=tuple(item.get("depends_on", [])),
            scope=item["scope"],
            skills=tuple(item.get("skills", [])),
            approval=item.get("approval"),
        )
        for item in config["agents"]
    ]
    ids = {task.id for task in tasks}
    if len(ids) != len(tasks):
        raise ValueError("agent ids must be unique")
    for task in tasks:
        unknown = set(task.depends_on) - ids
        if unknown:
            raise ValueError(f"{task.id} has unknown dependencies: {sorted(unknown)}")
        if task.approval and task.approval not in PROTECTED:
            raise ValueError(f"{task.id} has an unknown approval gate")
    levels(tasks)
    return config, tasks


def levels(tasks: list[Task]) -> list[list[Task]]:
    remaining = {task.id: task for task in tasks}
    done: set[str] = set()
    result: list[list[Task]] = []
    while remaining:
        ready = sorted(
            (task for task in remaining.values() if set(task.depends_on) <= done),
            key=lambda task: task.id,
        )
        if not ready:
            raise ValueError("agent dependencies contain a cycle")
        result.append(ready)
        for task in ready:
            done.add(task.id)
            del remaining[task.id]
    return result


def run(command: list[str], *, cwd: Path = ROOT, check: bool = True) -> str:
    completed = subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)
    if check and completed.returncode:
        raise RuntimeError(
            f"command failed ({completed.returncode}): {' '.join(command)}\n"
            f"{completed.stderr[-2000:]}"
        )
    return completed.stdout.strip()


def agent_worktree_path(run_id: str, task_id: str) -> Path:
    """Keep Git worktree paths short enough for Git for Windows."""
    safe_run = re.sub(r"[^a-zA-Z0-9._-]", "-", run_id)
    return STATE_ROOT / "wt" / safe_run / task_id


def allowed_data_roots() -> list[Path]:
    roots: list[Path] = []
    configured = os.environ.get("PILOT_ALLOWED_DATA_ROOTS", "")
    roots.extend(Path(value).expanduser().resolve() for value in configured.split(os.pathsep) if value)
    local_config = ROOT / ".pilot" / "allowed-data-roots.json"
    if local_config.is_file():
        data = json.loads(local_config.read_text(encoding="utf-8"))
        roots.extend(Path(value).expanduser().resolve() for value in data.get("roots", []))
    return list(dict.fromkeys(roots))


def resolve_dataset_path(value: str, roots: list[Path], label: str) -> Path:
    candidate = Path(value).expanduser()
    resolved = (candidate if candidate.is_absolute() else ROOT / candidate).resolve()
    normalized_roots = [root.expanduser().resolve() for root in roots]
    if not resolved.is_relative_to(ROOT.resolve()) and not any(
        resolved.is_relative_to(root) for root in normalized_roots
    ):
        raise ValueError(f"{label} is outside the repository and configured data roots: {value}")
    if not resolved.is_file():
        raise ValueError(f"{label} is missing: {value}")
    return resolved


def portable_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT.resolve()))
    except ValueError:
        return str(path)


def codex_executable() -> str | None:
    # On Windows, PATH can resolve the PowerShell shim (codex.ps1) before the
    # npm command shim. subprocess cannot execute a .ps1 file directly.
    if os.name == "nt":
        return shutil.which("codex.cmd") or shutil.which("codex.exe") or shutil.which("codex.bat")
    return shutil.which("codex")


def codex_command(arguments: list[str]) -> list[str]:
    executable = codex_executable()
    if not executable:
        raise RuntimeError("Codex CLI is unavailable; refusing to simulate agent execution")
    if os.name == "nt" and Path(executable).suffix.lower() in {".cmd", ".bat"}:
        # Let subprocess quote the executable path as an argv item. Passing a
        # pre-quoted command string through /s /c double-quotes paths with
        # spaces (such as a per-user npm install) and cmd.exe cannot resolve it.
        return ["cmd.exe", "/d", "/c", "call", executable, *arguments]
    return [executable, *arguments]


def codex_agent_command(worktree: Path, output: Path, prompt: str) -> list[str]:
    # --approve-for-me already selects Codex's workspace-write sandbox; the
    # CLI rejects passing --sandbox alongside it.
    return codex_command([
        "exec", "--json", "--approve-for-me", "--ephemeral", "-C", str(worktree),
        "-o", str(output), prompt,
    ])


def codex_authenticated() -> bool:
    executable = codex_executable()
    if not executable:
        return False
    result = subprocess.run(
        codex_command(["login", "status"]), cwd=ROOT, text=True,
        capture_output=True, check=False,
    )
    status = f"{result.stdout}\n{result.stderr}".casefold()
    if "not logged in" in status or "not authenticated" in status:
        return False
    # The CLI's status message is more specific than the exit code. On Windows
    # the .cmd shim can return a nonzero wrapper status even when Codex reports
    # a valid ChatGPT login, so recognize that explicit success as well.
    if re.search(r"\blogged in using\s+chatgpt\b", status):
        return True
    return result.returncode == 0


def inspect_inputs(config: dict[str, Any]) -> dict[str, Any]:
    data_root = ROOT / "data"
    pbf = sorted(str(path.relative_to(ROOT)) for path in data_root.rglob("*.pbf")) if data_root.exists() else []
    sqlite = sorted(
        str(path.relative_to(ROOT))
        for path in data_root.rglob("*")
        if path.is_file() and path.suffix.lower() in {".sqlite", ".sqlite3", ".db"}
    ) if data_root.exists() else []
    checkpoints = sorted(
        str(path.relative_to(ROOT))
        for path in data_root.rglob("*")
        if path.is_file() and "checkpoint" in path.name.lower()
    ) if data_root.exists() else []
    manifest_path = ROOT / config["input_manifest"]
    data_roots = allowed_data_roots()
    gstack = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "skills"
    skills = {
        name: (gstack / f"gstack-{name}" / "SKILL.md").is_file()
        for name in ("upgrade", "review", "health", "qa")
    }
    chromium = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    manifest = None
    input_digest = "no-manifest"
    stage_handoffs: dict[str, dict[str, str]] = {}
    manifest_datasets: list[dict[str, Any]] = []
    manifest_hashes: dict[Path, str] = {}
    if manifest_path.is_file():
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        if not isinstance(manifest, dict):
            raise ValueError("data/pilot/manifest.json must contain a JSON object")
        datasets = manifest.get("datasets", [])
        if not isinstance(datasets, list) or not datasets:
            raise ValueError("data/pilot/manifest.json must list at least one checksummed dataset")
        dataset_hashes = []
        for dataset in datasets:
            dataset_path = resolve_dataset_path(dataset["path"], data_roots, "dataset")
            expected = dataset.get("sha256")
            if not expected:
                raise ValueError(f"dataset must have a sha256 checksum: {dataset['path']}")
            with dataset_path.open("rb") as dataset_file:
                digest = hashlib.file_digest(dataset_file, "sha256").hexdigest()
            if digest != expected:
                raise ValueError(f"dataset checksum mismatch: {dataset['path']}")
            dataset_hashes.append(digest)
            manifest_hashes[dataset_path] = digest
            manifest_datasets.append({
                "path": portable_path(dataset_path),
                "sha256": digest,
                "source": str(dataset.get("source", "registered")),
                "size_bytes": dataset_path.stat().st_size,
            })
        stages = manifest.get("stages", {})
        if not isinstance(stages, dict):
            raise ValueError("manifest stages must be a task-id object")
        for task_id, stage in stages.items():
            if task_id not in {"data-extraction", "attraction-enrichment", "food-enrichment", "accommodation-enrichment"}:
                raise ValueError(f"unknown data stage in manifest: {task_id}")
            if not isinstance(stage, dict):
                raise ValueError(f"stage entry must be an object: {task_id}")
            if stage.get("status") not in {"pending", "in_progress", "resumable", "complete"}:
                raise ValueError(f"invalid status for manifest stage {task_id}")
            if stage["status"] in {"resumable", "complete"}:
                relative = stage.get("handoff_path")
                expected = stage.get("sha256")
                if not relative or not expected:
                    raise ValueError(f"{task_id} {stage['status']} stage requires a checksummed handoff")
                handoff_path = resolve_dataset_path(relative, data_roots, f"{task_id} handoff")
                with handoff_path.open("rb") as handoff_file:
                    actual = hashlib.file_digest(handoff_file, "sha256").hexdigest()
                if actual != expected:
                    raise ValueError(f"handoff checksum mismatch for {task_id}: {relative}")
                stage_handoffs[task_id] = {
                    "status": stage["status"],
                    "path": portable_path(handoff_path),
                    "sha256": actual,
                }
    # The Session C handoff index catalogs resumable outputs that are not all
    # datasets themselves (for example Markdown/JSON result checkpoints).
    # Validate those checksums too and include them in runtime discovery.
    indexed_checkpoints: set[str] = set()
    for handoff in stage_handoffs.values():
        handoff_path = resolve_dataset_path(handoff["path"], data_roots, "stage handoff")
        if handoff_path.name.lower() != "session-c-handoff-index.json":
            continue
        index = json.loads(handoff_path.read_text(encoding="utf-8"))
        for checkpoint in index.get("checkpoints", []):
            checkpoint_path = resolve_dataset_path(checkpoint["path"], data_roots, "checkpoint")
            expected = checkpoint.get("sha256")
            if not expected:
                raise ValueError(f"checkpoint must have a sha256 checksum: {checkpoint['path']}")
            actual = manifest_hashes.get(checkpoint_path)
            if actual is None:
                with checkpoint_path.open("rb") as checkpoint_file:
                    actual = hashlib.file_digest(checkpoint_file, "sha256").hexdigest()
            if actual != expected:
                raise ValueError(f"checkpoint checksum mismatch: {checkpoint['path']}")
            indexed_checkpoints.add(portable_path(checkpoint_path))
        for database in index.get("databases", []):
            database_path = resolve_dataset_path(database, data_roots, "checkpoint database")
            if database_path not in manifest_hashes:
                with database_path.open("rb") as database_file:
                    manifest_hashes[database_path] = hashlib.file_digest(database_file, "sha256").hexdigest()
    discovered_files: dict[str, set[str]] = {"pbf": set(pbf), "sqlite": set(sqlite), "checkpoints": set(checkpoints)}
    for dataset in manifest_datasets:
        path = Path(dataset["path"])
        if path.suffix.lower() == ".pbf":
            discovered_files["pbf"].add(dataset["path"])
        elif path.suffix.lower() in {".sqlite", ".sqlite3", ".db"}:
            discovered_files["sqlite"].add(dataset["path"])
        if "checkpoint" in path.name.lower():
            discovered_files["checkpoints"].add(dataset["path"])
    discovered_files["checkpoints"].update(indexed_checkpoints)
    if manifest is not None:
        input_digest = hashlib.sha256(manifest_bytes + "".join(dataset_hashes).encode()).hexdigest()
    approval_file = os.environ.get("PILOT_APPROVAL_FILE")
    approvals: list[str] = []
    if approval_file:
        approval_data = json.loads(Path(approval_file).read_text(encoding="utf-8"))
        approvals = list(approval_data.get("approved_actions", []))
    return {
        "branch": run(["git", "branch", "--show-current"]),
        "head": run(["git", "rev-parse", "HEAD"]),
        "manifest": str(manifest_path.relative_to(ROOT)) if manifest_path.exists() else None,
        "manifest_extraction_complete": bool(
            manifest and manifest.get("extraction", {}).get("status") == "complete"
        ),
        "manifest_extraction_state": (manifest or {}).get("extraction", {}).get("status"),
        "input_digest": input_digest,
        "stage_handoffs": stage_handoffs,
        "datasets": manifest_datasets,
        "pbf_files": sorted(discovered_files["pbf"]),
        "sqlite_files": sorted(discovered_files["sqlite"]),
        "checkpoints": sorted(discovered_files["checkpoints"]),
        "gstack_skills": skills,
        "chromium": chromium,
        "codex_cli": codex_executable(),
        "codex_auth": "authenticated" if codex_authenticated() else "not_authenticated",
        "allowed_data_roots": [str(path) for path in data_roots],
        "approved_actions": approvals,
        "protected_actions_enabled": sorted(PROTECTED & set(approvals)),
    }


def validate_run_id(value: str | None, prefix: str) -> str:
    run_id = value or f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    if run_id in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", run_id):
        raise ValueError("run id must be 1-64 letters, digits, dots, underscores, or hyphens")
    return run_id


def schedule(config: dict[str, Any], tasks: list[Task], inputs: dict[str, Any]) -> list[dict[str, Any]]:
    completed: set[str] = set()
    rows: list[dict[str, Any]] = []
    for number, wave in enumerate(levels(tasks), start=1):
        runnable: list[str] = []
        reused: list[str] = []
        blocked: dict[str, str] = {}
        for task in wave:
            handoff = inputs.get("stage_handoffs", {}).get(task.id)
            if handoff and handoff["status"] == "complete":
                reused.append(task.id)
                completed.add(task.id)
            elif handoff and handoff["status"] == "resumable":
                if task.approval and task.approval not in inputs["approved_actions"]:
                    blocked[task.id] = f"requires owner approval: {task.approval}"
                elif not set(task.depends_on) <= completed:
                    blocked[task.id] = "dependency is blocked or incomplete"
                else:
                    runnable.append(task.id)
            elif task.id == "data-extraction" and inputs["manifest_extraction_complete"]:
                reused.append(task.id)
                completed.add(task.id)
            elif task.approval and task.approval not in inputs["approved_actions"]:
                blocked[task.id] = f"requires owner approval: {task.approval}"
            elif task.id == "data-extraction" and not inputs["manifest"] and inputs["sqlite_files"]:
                blocked[task.id] = "SQLite data exists without a manifest; inspect and register its checkpoint state before resuming"
            elif task.id == "data-extraction" and not inputs["manifest"] and inputs["checkpoints"]:
                blocked[task.id] = "extraction checkpoints exist without a manifest; inspect them and resume from their exact position"
            elif task.id == "data-extraction" and not inputs["manifest"] and inputs["pbf_files"]:
                blocked[task.id] = "PBF source exists without an explicit checksummed resume manifest; do not start extraction yet"
            elif task.id == "data-extraction" and not inputs["manifest"]:
                blocked[task.id] = "no checksummed PBF/SQLite manifest; preserve existing extraction and wait for the source handoff"
            elif task.id == "data-extraction" and inputs["manifest_extraction_state"] not in {"pending", "in_progress", "resumable", "complete"}:
                blocked[task.id] = "manifest must explicitly mark extraction pending, in_progress, resumable, or complete"
            elif not set(task.depends_on) <= completed:
                blocked[task.id] = "dependency is blocked or incomplete"
            else:
                runnable.append(task.id)
                completed.add(task.id)
        rows.append({"wave": number, "ready": runnable, "reused": reused, "blocked": blocked})
    return rows


def execution_candidates(plan: list[dict[str, Any]], tasks: list[Task]) -> set[str]:
    """Include dependency-blocked tasks as candidates; cmd_run gates them at execution time."""
    candidates = {task_id for wave in plan for task_id in wave["ready"]}
    available = candidates | {task_id for wave in plan for task_id in wave.get("reused", [])}
    by_id = {task.id: task for task in tasks}
    for wave in plan:
        for task_id, reason in wave["blocked"].items():
            task = by_id.get(task_id)
            if (
                task
                and reason == "dependency is blocked or incomplete"
                and set(task.depends_on) <= available
            ):
                candidates.add(task_id)
                available.add(task_id)
    return candidates


def write_enrichment_integration_artifact(
    run_id: str,
    integration_path: Path,
    task_states: dict[str, Any],
) -> dict[str, str]:
    """Serialize validated isolated outputs into a review artifact; never write SQLite."""
    categories = {
        "attraction-enrichment": "attraction",
        "food-enrichment": "food",
        "accommodation-enrichment": "accommodation",
    }
    records: list[dict[str, Any]] = []
    summary: dict[str, Any] = {"run_id": run_id, "categories": {}}
    for task_id, category in categories.items():
        task_state = task_states.get(task_id, {})
        category_summary: dict[str, Any] = {
            "status": task_state.get("status", "not_run"),
            "candidate_rows": 0,
            "candidate_fields": 0,
        }
        if task_state.get("status") in {"complete", "deduplicated"}:
            output_dir = Path(task_state.get("output_dir") or (
                agent_worktree_path(run_id, task_id) / ".pilot-agent-output"
            ))
            if not output_dir.is_dir():
                output_dir = STATE_ROOT / run_id / "worktrees" / task_id / ".pilot-agent-output"
            manifest_path = output_dir / "inputs" / f"hyderabad-{category}.manifest.json"
            snapshot_path = output_dir / "inputs" / f"hyderabad-{category}.jsonl"
            snapshot_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            task = Task(task_id, task_id, (), "", (), None)
            snapshot = {
                "path": str(snapshot_path), "manifest": str(manifest_path),
                "category": category, "sha256": snapshot_manifest["snapshot_sha256"],
            }
            validate_enrichment_output(task, snapshot, output_dir)
            output_path = next(
                path for path in (
                    output_dir / f"{category}-enrichment.jsonl",
                    output_dir / f"hyderabad-{category}-enrichment.jsonl",
                ) if path.is_file()
            )
            for line in output_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                fields = row.get("fields_added", row.get("proposed_fields", row.get("additions", row.get("fields", []))))
                category_summary["candidate_rows"] += 1
                category_summary["candidate_fields"] += len(fields)
                records.append({"task": task_id, "category": category, "result": row})
            category_summary["snapshot_sha256"] = snapshot_manifest["snapshot_sha256"]
            category_summary["source_database_sha256"] = snapshot_manifest.get("source_sha256")
        else:
            category_summary["error"] = task_state.get("error", "no completed enrichment output")
        summary["categories"][category] = category_summary

    output_dir = integration_path / ".pilot-agent-output"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "hyderabad-enrichment.jsonl"
    content = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in records)
    temporary = output_path.with_suffix(".jsonl.tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, output_path)
    summary.update({
        "combined_path": str(output_path),
        "combined_sha256": hashlib.sha256(output_path.read_bytes()).hexdigest(),
        "combined_rows": len(records),
        "partial": any(value["status"] not in {"complete", "deduplicated"} for value in summary["categories"].values()),
    })
    manifest_path = output_dir / "hyderabad-enrichment.manifest.json"
    write_json_atomic(manifest_path, summary)
    return {"path": str(output_path), "manifest": str(manifest_path)}


def write_json_atomic(destination: Path, state: dict[str, Any]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, destination)


def write_checkpoint(run_id: str, state: dict[str, Any]) -> Path:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    destination = STATE_ROOT / f"{run_id}.json"
    write_json_atomic(destination, state)
    return destination


def prompt_for(
    task: Task,
    dependencies: dict[str, str],
    input_manifest: str,
    output_dir: Path,
    input_snapshot: dict[str, Any] | None = None,
) -> str:
    refs = "\n".join(f"- {key}: {value}" for key, value in sorted(dependencies.items())) or "- none"
    snapshot_text = ""
    if input_snapshot:
        snapshot_text = (
            "Read-only source snapshot: " + str(input_snapshot["path"]) + "\n"
            f"Snapshot manifest: {input_snapshot['manifest']}\n"
            f"Rows: {input_snapshot['record_count']} queued Hyderabad records for {input_snapshot['category']}.\n"
            "Existing field values and source tags are included. Do not repeat fields already sourced. "
            "The snapshot was copied from the registered Session C SQLite database opened read-only; "
            "write only new candidate evidence under PILOT_OUTPUT_DIR.\n"
            f"Write results to {input_snapshot['category']}-enrichment.jsonl under PILOT_OUTPUT_DIR, "
            "one object per input place: {\"place_id\":\"...\",\"canonical_name\":\"...\","
            "\"fields_added\":[{\"field_name\":\"...\",\"value_json\":\"...\","
            "\"source_name\":\"...\",\"source_url\":\"https://...\",\"license\":\"... or null\","
            "\"attribution\":\"...\",\"confidence\":0.0,\"status\":\"sourced_pending_review\"}],"
            "\"field_conflicts\":[],\"evidence_notes\":[]}. Put differing evidence for an existing field in "
            "field_conflicts and preserve the old value; do not overwrite or duplicate it in fields_added. "
            "Account for every input place, including unresolved cases. Do not write the input snapshot into results.\n"
        )
    return f"""You are the {task.name} specialist on the Localise rapid pilot.

Scope: {task.scope}
Preferred installed gstack skills: {', '.join('/' + skill for skill in task.skills) or 'none'}.

Repository constraints:
- Read README.md, repository rules, existing workflows, and relevant tests first.
- Preserve existing progress, PBF/SQLite files, extraction/enrichment checkpoints, and attribution.
- Never repeat a completed extraction or enrichment batch.
- Use free, authorized sources only (OpenStreetMap, Wikidata, Wikipedia, and official tourism sources); do not use paid-provider APIs or purchase credits.
- Process Hyderabad first, then continue with other cities only after Hyderabad's eligible records are handled.
- Treat every shared source SQLite database as read-only. Write enrichment results only under PILOT_OUTPUT_DIR in task-specific JSONL or SQLite files; never open a shared database for writing.
- Integration is serialized after verification. Only the integration task may combine isolated outputs, and it must not modify a production database.
- Do not write production data, run destructive operations, or deploy production.
- Do not invoke paid providers unless the task has its explicit owner-approval gate; no paid-provider credentials are passed by default.
- Make focused edits only in this isolated task worktree. Do not push or merge branches.
- Do not commit; the coordinator commits only safe source changes after checking every changed path.
- Run relevant existing checks and report exact commands and outcomes.

Input manifest: {input_manifest}
{snapshot_text}Registered Session B/C data roots and checkpoint references are read-only inputs. Do not expect them inside this Git worktree.
Completed dependency handoffs:
{refs}

Complete the assigned scope autonomously using the repository evidence and dependency handoffs above. Do not ask the owner what to do next. Inspect the relevant implementation and tests, perform the highest-priority safe work in scope, and run the relevant available checks. For analysis-only or externally blocked work, write an evidence-backed report that names the files inspected, checks run, concrete findings, and the precise blocker. Acknowledgements and plans without execution are not completion. Save a concise handoff as your final response, and leave unverified facts unresolved.
Isolated output directory: {output_dir}
"""


def validate_task_handoff(task: Task, handoff: str) -> None:
    normalized = " ".join(handoff.casefold().split())
    if len(normalized) < 240:
        raise RuntimeError(f"{task.id} returned an empty or acknowledgement-only handoff")
    filler = (
        "understood. i'll handle",
        "understood, i'll handle",
        "what should i take on first",
        "send me the issue or failing behavior",
        "let me know what you would like",
    )
    if any(phrase in normalized for phrase in filler):
        raise RuntimeError(f"{task.id} asked for direction instead of completing its assigned scope")
    evidence_terms = (
        "verified", "check", "test", "command", "file", "implemented", "changed", "added",
        "finding", "blocker", "evidence", "not available", "not performed", "reviewed",
    )
    if not any(term in normalized for term in evidence_terms):
        raise RuntimeError(f"{task.id} handoff contains no concrete work or verification evidence")


def materialize_agent_input(task: Task, inputs: dict[str, Any], worktree: Path) -> dict[str, Any] | None:
    category = {
        "attraction-enrichment": "attraction",
        "food-enrichment": "food",
        "accommodation-enrichment": "accommodation",
    }.get(task.id)
    if not category:
        return None

    roots = [Path(root).resolve() for root in inputs.get("allowed_data_roots", [])]
    source = next(
        (
            Path(value).resolve()
            for value in inputs.get("sqlite_files", [])
            if Path(value).name.casefold() == "staging.sqlite3"
            and any(Path(value).resolve().is_relative_to(root) for root in roots)
        ),
        None,
    )
    if source is None:
        raise RuntimeError("registered Session C staging.sqlite3 was not discovered; refusing empty enrichment")
    if not source.is_file():
        raise RuntimeError(f"registered Session C database is missing: {source}")

    database_uri = source.as_uri() + "?mode=ro&immutable=1"
    connection = sqlite3.connect(database_uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        records = connection.execute(
            """
            SELECT p.place_id, p.city, p.canonical_name, p.category, p.latitude, p.longitude,
                   p.source_name, p.source_id, p.source_url, p.source_payload_json,
                   q.priority_score, m.distance_km
              FROM places AS p
              JOIN city_memberships AS m USING (place_id)
              JOIN enrichment_queue AS q USING (place_id)
             WHERE m.city_key = 'hyderabad'
               AND m.review_state = 'accepted_pending_review'
               AND p.eligibility_status = 'eligible'
               AND p.category = ?
               AND q.queue_status = 'queued'
             ORDER BY q.priority_score DESC, q.created_at, p.place_id
             LIMIT ?
            """,
            (category, INITIAL_HYDERABAD_BATCH_SIZE),
        ).fetchall()
        if not records:
            raise RuntimeError(f"no queued Hyderabad {category} records found; refusing empty enrichment")
        rows: list[dict[str, Any]] = []
        for record in records:
            row = dict(record)
            row["source_payload"] = json.loads(row.pop("source_payload_json"))
            row["existing_fields"] = [
                dict(field)
                for field in connection.execute(
                    """
                    SELECT field_name, value_json, status, source_name, source_id, source_url,
                           license, attribution, confidence, content_hash
                      FROM field_values WHERE place_id = ? ORDER BY field_name, source_name, source_id
                    """,
                    (row["place_id"],),
                )
            ]
            rows.append(row)
    finally:
        connection.close()

    snapshot_dir = worktree / ".pilot-agent-output" / "inputs"
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = snapshot_dir / f"hyderabad-{category}.jsonl"
    content = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    snapshot_path.write_text(content, encoding="utf-8")
    snapshot_hash = hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
    source_metadata = next(
        (dataset for dataset in inputs.get("datasets", []) if Path(dataset["path"]).resolve() == source),
        {},
    )
    snapshot_manifest = {
        "protocol": AGENT_INPUT_PROTOCOL_VERSION,
        "source_database": str(source),
        "source_sha256": source_metadata.get("sha256"),
        "source": "Session C registered root; SQLite URI mode=ro,immutable=1",
        "category": category,
        "city_key": "hyderabad",
        "queue_status": "queued",
        "record_count": len(rows),
        "snapshot_sha256": snapshot_hash,
        "existing_checkpoint_refs": [
            value for value in inputs.get("checkpoints", [])
            if Path(value).name.casefold() in {"checkpoint.json", "safe_resume.md"}
            and Path(value).parent.name.casefold() in {"enrichment", "data"}
        ][:4] + [
            str((ROOT / stage["path"]).resolve())
            for stage in inputs.get("stage_handoffs", {}).values()
            if stage.get("status") == "resumable" and stage.get("path")
        ][:1],
    }
    manifest_path = snapshot_dir / f"hyderabad-{category}.manifest.json"
    manifest_path.write_text(json.dumps(snapshot_manifest, indent=2) + "\n", encoding="utf-8")
    return {
        "path": str(snapshot_path),
        "manifest": str(manifest_path),
        "record_count": len(rows),
        "category": category,
        "sha256": snapshot_hash,
    }


def agent_input_unchanged(snapshot: dict[str, Any] | None) -> bool:
    if not snapshot:
        return True
    path = Path(snapshot["path"])
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == snapshot["sha256"]


def validate_enrichment_output(task: Task, snapshot: dict[str, Any] | None, results_dir: Path) -> None:
    if not snapshot:
        return
    candidates = (
        results_dir / f"{snapshot['category']}-enrichment.jsonl",
        results_dir / f"hyderabad-{snapshot['category']}-enrichment.jsonl",
    )
    expected_path = next((path for path in candidates if path.is_file()), candidates[0])
    if not expected_path.is_file() or expected_path.stat().st_size == 0:
        raise RuntimeError(f"agent produced no verified enrichment rows at {expected_path}")
    input_rows = [
        json.loads(line)
        for line in Path(snapshot["path"]).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    allowed_ids = {row["place_id"] for row in input_rows}
    existing_fields = {
        row["place_id"]: {field["field_name"]: field.get("value_json") for field in row.get("existing_fields", [])}
        for row in input_rows
    }
    seen_places: set[str] = set()
    seen_fields: set[tuple[str, str]] = set()
    output_count = 0
    conflict_count = 0
    evidence_only_count = 0
    for line_number, line in enumerate(expected_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"invalid JSONL at {expected_path}:{line_number}: {error}") from error
        if not isinstance(row, dict):
            raise RuntimeError(f"enrichment row {line_number} must be a JSON object")
        place_id = row.get("place_id")
        if place_id not in allowed_ids:
            raise RuntimeError(f"enrichment row {line_number} references a place outside its snapshot")
        if place_id in seen_places:
            raise RuntimeError(f"duplicate place in enrichment output: {place_id}")
        seen_places.add(place_id)
        if row.get("input_snapshot_sha256") not in (None, snapshot.get("sha256")):
            raise RuntimeError(f"enrichment row {line_number} references a different input snapshot")
        fields = row.get("fields_added", row.get("proposed_fields", row.get("additions", row.get("fields"))))
        if not isinstance(fields, list):
            raise RuntimeError(f"enrichment row {line_number} must contain an additions list")
        if not fields:
            evidence_only_count += 1
        for field in fields:
            field_name = field.get("field_name") if isinstance(field, dict) else None
            if not isinstance(field_name, str) or not field_name.strip():
                raise RuntimeError(f"enrichment row {line_number} has a blank field name")
            if not field.get("source_name") or not str(field.get("source_url", "")).startswith("https://"):
                raise RuntimeError(f"enrichment row {line_number} lacks an HTTPS source citation")
            value_json = field.get("value_json")
            value = field.get("value")
            if value_json is not None:
                try:
                    candidate_value = json.loads(value_json) if isinstance(value_json, str) else value_json
                except json.JSONDecodeError as error:
                    raise RuntimeError(f"enrichment row {line_number} has invalid value_json") from error
            else:
                candidate_value = value
            if candidate_value is None:
                raise RuntimeError(f"enrichment row {line_number} has no field value")
            confidence = field.get("confidence")
            if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
                raise RuntimeError(f"enrichment row {line_number} has invalid confidence")
            if field_name in existing_fields[place_id]:
                prior_raw = existing_fields[place_id][field_name]
                try:
                    prior_value = json.loads(prior_raw) if isinstance(prior_raw, str) else prior_raw
                except (TypeError, json.JSONDecodeError):
                    prior_value = prior_raw
                if candidate_value == prior_value:
                    raise RuntimeError(f"enrichment row {line_number} repeats an identical existing field")
                notes = row.get("evidence_notes", [])
                if not isinstance(notes, list):
                    notes = [notes]
                review_notes = row.get("review_notes", [])
                if not isinstance(review_notes, list):
                    review_notes = [review_notes]
                notes.extend(review_notes)
                notes.append(row.get("review_note", ""))
                review_text = " ".join(str(note) for note in notes).casefold()
                if field.get("status") != "conflicting" and not any(
                    marker in review_text for marker in ("conflict", "differs", "stale", "mismatch", "review")
                ):
                    raise RuntimeError(f"enrichment row {line_number} repeats an existing field without conflict evidence")
                conflict_count += 1
                continue
            key = (place_id, field_name)
            if key in seen_fields:
                raise RuntimeError(f"duplicate enrichment field in output: {place_id}/{field_name}")
            seen_fields.add(key)
            output_count += 1
        if not fields and not (
            row.get("evidence_notes") or row.get("review_note") or row.get("review_notes")
            or row.get("enrichment_status") or row.get("status")
        ):
            raise RuntimeError(f"enrichment row {line_number} has neither new fields nor an evidence note")
    if seen_places != allowed_ids:
        raise RuntimeError("enrichment output must account for every place in the Hyderabad input snapshot")
    if output_count == 0 and conflict_count == 0 and evidence_only_count == 0:
        raise RuntimeError(f"agent produced no new sourced field candidates for {task.id}")
    output_manifest_candidates = (
        results_dir / f"{snapshot['category']}-enrichment.manifest.json",
        results_dir / f"hyderabad-{snapshot['category']}-enrichment.manifest.json",
    )
    output_manifest_path = next((path for path in output_manifest_candidates if path.is_file()), None)
    if output_manifest_path:
        output_manifest = json.loads(output_manifest_path.read_text(encoding="utf-8"))
        if output_manifest.get("input_snapshot_sha256") not in (None, snapshot.get("sha256")):
            raise RuntimeError("enrichment output manifest references a different input snapshot")
        if output_manifest.get("record_count") not in (None, len(seen_places)):
            raise RuntimeError("enrichment output manifest record count does not match the verified rows")
        if output_manifest.get("output_sha256"):
            with expected_path.open("rb") as stream:
                actual_output_sha = hashlib.file_digest(stream, "sha256").hexdigest()
            if output_manifest["output_sha256"] != actual_output_sha:
                raise RuntimeError("enrichment output manifest checksum does not match the output JSONL")


def reuse_prior_agent_artifact(
    task: Task,
    current_run_id: str,
    input_digest: str,
    snapshot: dict[str, Any],
    worktree: Path,
) -> bool:
    """Reuse a previous validated-snapshot output instead of repeating source research."""
    category = snapshot["category"]
    for checkpoint_path in sorted(STATE_ROOT.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True):
        if checkpoint_path.stem == current_run_id:
            continue
        try:
            state = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if state.get("mode") != "executed" or state.get("inputs", {}).get("input_digest") != input_digest:
            continue
        task_state = state.get("tasks", {}).get(task.id, {})
        if task_state.get("status") not in {"failed", "complete", "deduplicated", "integration-conflict"}:
            continue
        source_dir = Path(task_state.get("output_dir") or (
            agent_worktree_path(state.get("run_id", checkpoint_path.stem), task.id)
            / ".pilot-agent-output"
        ))
        if not source_dir.is_dir():
            source_dir = STATE_ROOT / state.get("run_id", checkpoint_path.stem) / "worktrees" / task.id / ".pilot-agent-output"
        source_manifest_path = source_dir / "inputs" / f"hyderabad-{category}.manifest.json"
        try:
            source_manifest = json.loads(source_manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if source_manifest.get("snapshot_sha256") != snapshot.get("sha256"):
            continue
        candidates = (
            source_dir / f"{category}-enrichment.jsonl",
            source_dir / f"hyderabad-{category}-enrichment.jsonl",
        )
        source_output = next((path for path in candidates if path.is_file()), None)
        if source_output is None:
            continue
        source_handoffs = (
            source_dir.parent / ".pilot-handoff.md",
            source_dir / f"{category}-enrichment-handoff.md",
            source_dir / f"hyderabad-{category}-enrichment-handoff.md",
            source_dir / f"{category}-enrichment-summary.md",
        )
        source_handoff = next((path for path in source_handoffs if path.is_file() and path.stat().st_size), None)
        if source_handoff is None:
            continue
        target_dir = worktree / ".pilot-agent-output"
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_output, target_dir / source_output.name)
        shutil.copy2(source_handoff, worktree / ".pilot-handoff.md")
        try:
            validate_enrichment_output(task, snapshot, target_dir)
        except RuntimeError:
            (target_dir / source_output.name).unlink(missing_ok=True)
            (worktree / ".pilot-handoff.md").unlink(missing_ok=True)
            continue
        return True
    return False


def task_fingerprint(
    task: Task,
    base_sha: str,
    input_digest: str,
    dependency_handoffs: dict[str, str] | None = None,
) -> str:
    raw = json.dumps({
        "task": task.id,
        "base": base_sha,
        "input": input_digest,
        "agent_input_protocol": AGENT_INPUT_PROTOCOL_VERSION,
        "dependencies": dependency_handoffs or {},
        "handoff_protocol": TASK_HANDOFF_PROTOCOL_VERSION,
    }, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def retryable_agent_error(stderr: str) -> bool:
    terminal_errors = (
        "unexpected argument",
        "cannot be used with",
        "unrecognized option",
        "not logged in",
        "authentication required",
        "failed to initialize in-process app-server client",
        "http 401",
        "http 403",
        "401 unauthorized",
        "403 forbidden",
    )
    folded = stderr.casefold()
    return not any(marker in folded for marker in terminal_errors)


def commit_agent_changes(worktree: Path, task: Task) -> bool:
    """Commit safe source changes without staging datasets, checkpoints, or secrets."""
    with GIT_WRITE_LOCK:
        names = set(run(["git", "-C", str(worktree), "diff", "--name-only"]).splitlines())
        names.update(run(["git", "-C", str(worktree), "diff", "--cached", "--name-only"]).splitlines())
        untracked = subprocess.run(
            ["git", "-C", str(worktree), "ls-files", "--others", "--exclude-standard", "-z"],
            text=True, capture_output=True, check=True,
        ).stdout
        names.update(path for path in untracked.split("\0") if path)
        # Agent result artifacts stay in their isolated task worktree for the
        # serialized integration stage; they are never source commits.
        names = {name for name in names if not name.startswith(".pilot-agent-output/")}
        if not names:
            return False
        protected = []
        for name in sorted(names):
            path = Path(name)
            if (
                name.startswith(".pilot/")
                or name.startswith("data/")
                or "checkpoint" in path.name.lower()
                or path.suffix.lower() in {".pbf", ".sqlite", ".sqlite3", ".db"}
                or path.name.lower().startswith((".env", ".dev.vars"))
                or "secret" in path.name.lower()
            ):
                protected.append(name)
        if protected:
            raise RuntimeError(
                "refusing to stage protected dataset/checkpoint/secret paths: " + ", ".join(protected)
            )
        for name in sorted(names):
            run(["git", "-C", str(worktree), "add", "-A", "--", name])
        run(["git", "-C", str(worktree), "diff", "--cached", "--check"])
        if run(["git", "-C", str(worktree), "diff", "--cached", "--name-only"]):
            run(["git", "-C", str(worktree), "commit", "-m", f"pilot({task.id}): agent handoff"])
            return True
        return False


def execute_task(
    task: Task,
    run_id: str,
    base_sha: str,
    integration_branch: str,
    dependency_handoffs: dict[str, str],
    input_manifest: str,
    input_digest: str,
    config: dict[str, Any],
    inputs: dict[str, Any],
) -> dict[str, Any]:
    safe_run = re.sub(r"[^a-zA-Z0-9._-]", "-", run_id)
    branch = f"pilot/{safe_run}/{task.id}"
    worktree = agent_worktree_path(safe_run, task.id)
    worktree.parent.mkdir(parents=True, exist_ok=True)
    actual_base = run(["git", "rev-parse", integration_branch])
    fingerprint = task_fingerprint(task, actual_base, input_digest, dependency_handoffs)
    completions_path = STATE_ROOT / "completions.json"
    if completions_path.exists():
        completions = json.loads(completions_path.read_text(encoding="utf-8"))
        prior = completions.get(fingerprint)
        if prior:
            return {**prior, "status": "deduplicated", "fingerprint": fingerprint}
    with GIT_WRITE_LOCK:
        if worktree.exists():
            existing_branch = run(["git", "-C", str(worktree), "branch", "--show-current"])
            if existing_branch != branch:
                raise RuntimeError(f"refusing to reuse {worktree}; it is on {existing_branch}, expected {branch}")
        else:
            branches = run(["git", "branch", "--list", branch])
            if branches:
                run(["git", "worktree", "add", str(worktree), branch])
            else:
                run(["git", "worktree", "add", "-b", branch, str(worktree), integration_branch])
    output = worktree / ".pilot-handoff.md"
    persisted_handoff = STATE_ROOT / safe_run / f"{task.id}.md"
    task_checkpoint = STATE_ROOT / safe_run / f"{task.id}.json"
    if task_checkpoint.is_file():
        recovered = json.loads(task_checkpoint.read_text(encoding="utf-8"))
        if (
            recovered.get("fingerprint") == fingerprint
            and recovered.get("status") in {"handoff_saved", "complete"}
            and persisted_handoff.is_file()
        ):
            if recovered["status"] == "handoff_saved":
                commit_agent_changes(worktree, task)
                recovered["status"] = "complete"
                write_json_atomic(task_checkpoint, recovered)
            return {
                "task": task.id, "status": "complete", "branch": branch,
                "fingerprint": fingerprint, "attempts": recovered.get("attempts", 1),
                "handoff": str(persisted_handoff),
                "output_dir": recovered.get("output_dir", str(worktree / ".pilot-agent-output")),
                "recovered": True,
            }
    max_attempts = config["max_repair_attempts"] + 1 if task.id == "bug-fixing" else 2
    state_path = STATE_ROOT / f"{safe_run}.json"
    prior: dict[str, Any] = {}
    if state_path.exists():
        prior = json.loads(state_path.read_text(encoding="utf-8"))
    prior_task = prior.get("tasks", {}).get(task.id, {})
    if prior_task.get("fingerprint") == fingerprint and prior_task.get("status") == "complete":
        return {"task": task.id, "status": "deduplicated", "branch": branch, "fingerprint": fingerprint}

    codex_executable()
    output_dir = worktree / ".pilot-agent-output"
    results_dir = output_dir
    results_dir.mkdir(parents=True, exist_ok=True)
    snapshot = materialize_agent_input(task, inputs, worktree)
    if task.id == "data-coordinate-verification" and dependency_handoffs.get("serialized_enrichment_inputs"):
        try:
            serialized = json.loads(dependency_handoffs["serialized_enrichment_inputs"])
            source_jsonl = Path(serialized["path"])
            source_manifest = Path(serialized["manifest"])
        except (json.JSONDecodeError, KeyError, TypeError):
            raise RuntimeError("serialized enrichment input reference is invalid")
        if source_jsonl.is_file() and source_manifest.is_file():
            input_dir = output_dir / "inputs"
            input_dir.mkdir(parents=True, exist_ok=True)
            target_jsonl = input_dir / "hyderabad-enrichment.jsonl"
            target_manifest = input_dir / "hyderabad-enrichment.manifest.json"
            shutil.copy2(source_jsonl, target_jsonl)
            shutil.copy2(source_manifest, target_manifest)
            dependency_handoffs["serialized_enrichment_inputs"] = (
                f"Coordinator serialized output: {target_jsonl}\n"
                f"Manifest: {target_manifest}\n"
                "This is a partial, review-only JSONL artifact; source SQLite was not modified."
            )
    reusable_output = False
    if snapshot:
        if output.is_file() and output.read_text(encoding="utf-8").strip():
            try:
                validate_enrichment_output(task, snapshot, results_dir)
                reusable_output = True
            except RuntimeError:
                pass
        if not reusable_output:
            reusable_output = reuse_prior_agent_artifact(task, safe_run, input_digest, snapshot, worktree)
    if reusable_output:
        handoff_text = output.read_text(encoding="utf-8")
        handoff_temporary = persisted_handoff.with_suffix(".md.tmp")
        handoff_temporary.parent.mkdir(parents=True, exist_ok=True)
        handoff_temporary.write_text(handoff_text, encoding="utf-8")
        os.replace(handoff_temporary, persisted_handoff)
        output.unlink()
        commit_agent_changes(worktree, task)
        write_json_atomic(task_checkpoint, {
            "task": task.id, "status": "complete", "branch": branch,
            "fingerprint": fingerprint, "attempts": prior_task.get("attempts", 0),
            "output_dir": str(results_dir), "recovered_output": True,
        })
        return {
            "task": task.id, "status": "complete", "branch": branch,
            "fingerprint": fingerprint, "attempts": prior_task.get("attempts", 0),
            "handoff": str(persisted_handoff), "output_dir": str(results_dir),
            "recovered_output": True,
        }
    prompt = prompt_for(task, dependency_handoffs, input_manifest, results_dir, snapshot)
    for attempt in range(1, max_attempts + 1):
        if output.exists():
            output.unlink()
        cmd = codex_agent_command(worktree, output, prompt)
        agent_env = os.environ.copy()
        agent_env["PILOT_OUTPUT_DIR"] = str(results_dir)
        completed = subprocess.run(cmd, text=True, capture_output=True, check=False, env=agent_env)
        if completed.returncode == 0 and not agent_input_unchanged(snapshot):
            completed = subprocess.CompletedProcess(
                cmd, 1, completed.stdout, "Codex modified its read-only input snapshot"
            )
        if completed.returncode == 0:
            try:
                validate_enrichment_output(task, snapshot, results_dir)
            except RuntimeError as error:
                completed = subprocess.CompletedProcess(cmd, 1, completed.stdout, str(error))
        if completed.returncode == 0:
            if not output.is_file() or not output.read_text(encoding="utf-8").strip():
                completed = subprocess.CompletedProcess(
                    cmd, 1, completed.stdout, "Codex returned success without a handoff file"
                )
                continue
            handoff_text = output.read_text(encoding="utf-8")
            try:
                validate_task_handoff(task, handoff_text)
            except RuntimeError as error:
                completed = subprocess.CompletedProcess(cmd, 1, completed.stdout, str(error))
                if attempt < max_attempts:
                    continue
                break
            handoff_temporary = persisted_handoff.with_suffix(".md.tmp")
            handoff_temporary.parent.mkdir(parents=True, exist_ok=True)
            handoff_temporary.write_text(handoff_text, encoding="utf-8")
            os.replace(handoff_temporary, persisted_handoff)
            write_json_atomic(task_checkpoint, {
                "task": task.id, "status": "handoff_saved", "branch": branch,
                "fingerprint": fingerprint, "attempts": attempt,
                "output_dir": str(results_dir),
            })
            output.unlink()
            commit_agent_changes(worktree, task)
            write_json_atomic(task_checkpoint, {
                "task": task.id, "status": "complete", "branch": branch,
                "fingerprint": fingerprint, "attempts": attempt,
                "output_dir": str(results_dir),
            })
            result = {
                "task": task.id, "status": "complete", "branch": branch,
                "fingerprint": fingerprint, "attempts": attempt,
                "handoff": str(persisted_handoff), "output_dir": str(results_dir),
                "events_log": completed.stdout[-4000:],
            }
            return result
        if attempt < max_attempts and retryable_agent_error(completed.stderr):
            backoffs = config["retry_backoff_seconds"]
            time.sleep(backoffs[min(attempt - 1, len(backoffs) - 1)])
        else:
            break
    return {
        "task": task.id, "status": "failed", "branch": branch,
        "fingerprint": fingerprint, "attempts": attempt,
        "error": completed.stderr[-2000:],
    }


def cmd_plan(args: argparse.Namespace) -> int:
    config, tasks = load_config(Path(args.config) if args.config else CONFIG)
    for wave_number, wave in enumerate(levels(tasks), start=1):
        print(f"wave {wave_number}: " + ", ".join(task.id for task in wave))
    print(f"parallel limit: {config['max_parallel']}; repair attempts: {config['max_repair_attempts']}")
    print("execution: real Codex CLI subagents only; no agent work is simulated")
    return 0


def cmd_dry_run(args: argparse.Namespace) -> int:
    config, tasks = load_config(Path(args.config) if args.config else CONFIG)
    inputs = inspect_inputs(config)
    plan = schedule(config, tasks, inputs)
    run_id = validate_run_id(args.run_id, "dry")
    state = {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": "dry-run",
        "agents_executed": 0,
        "inputs": inputs,
        "plan": plan,
        "tasks": {},
    }
    path = write_checkpoint(run_id, state)
    print(json.dumps({**state, "checkpoint": str(path.relative_to(ROOT))}, indent=2))
    print("No agent execution was simulated or launched.")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    if os.environ.get("PILOT_ALLOW_PROVIDER_USAGE") != "1":
        print("Set PILOT_ALLOW_PROVIDER_USAGE=1 after owner approval before using Codex provider capacity.", file=sys.stderr)
        return 2
    config, tasks = load_config(Path(args.config) if args.config else CONFIG)
    inputs = inspect_inputs(config)
    plan = schedule(config, tasks, inputs)
    ready = execution_candidates(plan, tasks)
    if not ready:
        print("No runnable agents: inspect the dataset handoff and approval gates.", file=sys.stderr)
        return 2
    if not codex_authenticated():
        print("Codex CLI authentication is unavailable; run `codex login` before launching agents.", file=sys.stderr)
        return 2
    run_id = validate_run_id(args.run_id, "run")
    base_sha = inputs["head"]
    integration_branch = f"pilot/{run_id}/integration"
    integration_path = STATE_ROOT / run_id / "integration"
    integration_path.parent.mkdir(parents=True, exist_ok=True)
    handoffs: dict[str, str] = {}
    task_states: dict[str, Any] = {}
    checkpoint_path = STATE_ROOT / f"{run_id}.json"
    if checkpoint_path.exists():
        prior_state = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        if prior_state.get("base") != base_sha:
            raise RuntimeError("run checkpoint base changed; use a new run id to avoid mixing branches")
        task_states.update(prior_state.get("tasks", {}))
        handoffs.update(prior_state.get("completed_handoffs", {}))
    if integration_path.exists():
        existing_branch = run(["git", "-C", str(integration_path), "branch", "--show-current"])
        if existing_branch != integration_branch:
            raise RuntimeError(f"refusing to resume integration worktree on branch {existing_branch}")
    else:
        branches = run(["git", "branch", "--list", integration_branch])
        if branches:
            run(["git", "worktree", "add", str(integration_path), integration_branch])
        else:
            run(["git", "worktree", "add", "-b", integration_branch, str(integration_path), base_sha])
    if inputs["manifest_extraction_complete"]:
        handoffs["data-extraction"] = inputs["manifest"] or "reused manifest checkpoint"
    for task_id, stage in inputs.get("stage_handoffs", {}).items():
        if stage["status"] == "complete":
            handoffs[task_id] = stage["path"]
    def persist_run_state() -> None:
        write_checkpoint(run_id, {
            "run_id": run_id, "mode": "executed", "base": base_sha,
            "integration_branch": integration_branch, "inputs": inputs,
            "tasks": task_states, "completed_handoffs": handoffs,
        })

    enrichment_artifacts: dict[str, str] | None = None
    for wave in levels(tasks):
        def partial_verification_ready(task: Task) -> bool:
            if task.id != "data-coordinate-verification":
                return False
            states = [task_states.get(dep, {}).get("status") for dep in task.depends_on]
            return (
                bool(states)
                and all(status in {"complete", "deduplicated", "failed", "integration-conflict"} for status in states)
                and any(status in {"complete", "deduplicated"} for status in states)
            )

        eligible = [
            task for task in wave
            if task.id in ready
            and task_states.get(task.id, {}).get("status") not in {"complete", "deduplicated"}
            and (set(task.depends_on) <= set(handoffs) or partial_verification_ready(task))
        ]
        if not eligible:
            continue
        for task in eligible:
            task_states[task.id] = {
                "task": task.id, "status": "running",
                "branch": f"pilot/{re.sub(r'[^a-zA-Z0-9._-]', '-', run_id)}/{task.id}",
            }
        persist_run_state()
        with concurrent.futures.ThreadPoolExecutor(max_workers=config["max_parallel"]) as pool:
            futures = {}
            for task in eligible:
                dependency_refs = {
                    dep: handoffs.get(dep, (
                        f"Task status={task_states.get(dep, {}).get('status', 'unknown')}; "
                        f"no completed output. {task_states.get(dep, {}).get('error', '')}"
                    ))
                    for dep in task.depends_on
                }
                if task.id == "data-coordinate-verification" and enrichment_artifacts:
                    dependency_refs["serialized_enrichment_inputs"] = json.dumps(enrichment_artifacts)
                if task.id in inputs.get("stage_handoffs", {}) and inputs["stage_handoffs"][task.id]["status"] == "resumable":
                    dependency_refs["existing_stage_checkpoint"] = inputs["stage_handoffs"][task.id]["path"]
                futures[pool.submit(
                    execute_task, task, run_id, base_sha, integration_branch,
                    dependency_refs,
                    str((ROOT / inputs["manifest"]).resolve()) if inputs["manifest"] else "",
                    inputs["input_digest"], config, inputs,
                )] = task
            for future in concurrent.futures.as_completed(futures):
                task = futures[future]
                try:
                    result = future.result()
                except Exception as error:  # checkpoint failed agent futures without losing sibling results
                    result = {
                        "task": task.id, "status": "failed",
                        "branch": f"pilot/{re.sub(r'[^a-zA-Z0-9._-]', '-', run_id)}/{task.id}",
                        "error": str(error)[-2000:],
                    }
                task_states[result["task"]] = result
                if result["status"] in {"complete", "deduplicated"}:
                    with GIT_WRITE_LOCK:
                        merge = subprocess.run(
                            ["git", "-C", str(integration_path), "merge", "--no-edit", result["branch"]],
                            text=True, capture_output=True, check=False,
                        )
                    if merge.returncode:
                        result["status"] = "integration-conflict"
                        result["error"] = merge.stderr[-2000:]
                    else:
                        handoffs[result["task"]] = result["handoff"]
                        if result.get("output_dir"):
                            handoffs[result["task"]] += f"\nIsolated output directory: {result['output_dir']}"
                        if result["status"] == "complete" and result.get("fingerprint"):
                            completions_path = STATE_ROOT / "completions.json"
                            completions = json.loads(completions_path.read_text(encoding="utf-8")) if completions_path.exists() else {}
                            completions[result["fingerprint"]] = {
                                key: value for key, value in result.items() if key != "events_log"
                            }
                            write_json_atomic(completions_path, completions)
                persist_run_state()
        if any(task.id in {"attraction-enrichment", "food-enrichment", "accommodation-enrichment"} for task in wave):
            enrichment_artifacts = write_enrichment_integration_artifact(run_id, integration_path, task_states)
            handoffs["serialized-enrichment-inputs"] = json.dumps(enrichment_artifacts)
            persist_run_state()
    print(json.dumps({"run_id": run_id, "tasks": task_states, "integration_branch": integration_branch}, indent=2))
    return 0 if all(task_states.get(task_id, {}).get("status") in {"complete", "deduplicated"} for task_id in ready) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="print the dependency graph without running agents")
    plan.add_argument("--config")
    plan.set_defaults(func=cmd_plan)
    dry = sub.add_parser("dry-run", help="inspect actual inputs and record a non-agent checkpoint")
    dry.add_argument("--run-id")
    dry.add_argument("--config")
    dry.set_defaults(func=cmd_dry_run)
    execute = sub.add_parser("run", help="launch real Codex agents in per-task Git worktrees")
    execute.add_argument("--run-id")
    execute.add_argument("--config")
    execute.set_defaults(func=cmd_run)
    args = parser.parse_args()
    try:
        return args.func(args)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as error:
        print(f"pilot coordinator: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
