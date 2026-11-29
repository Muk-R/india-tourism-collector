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
import subprocess
import sys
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
        return ["cmd.exe", "/d", "/s", "/c", subprocess.list2cmdline([executable, *arguments])]
    return [executable, *arguments]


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


def prompt_for(task: Task, dependencies: dict[str, str], input_manifest: str, output_dir: Path) -> str:
    refs = "\n".join(f"- {key}: {value}" for key, value in sorted(dependencies.items())) or "- none"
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
Completed dependency handoffs:
{refs}

Complete the assigned scope, save a concise handoff as your final response, and leave unverified facts unresolved.
Isolated output directory: {output_dir}
"""


def task_fingerprint(task: Task, base_sha: str, input_digest: str) -> str:
    raw = json.dumps({"task": task.id, "base": base_sha, "input": input_digest}, sort_keys=True)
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
) -> dict[str, Any]:
    safe_run = re.sub(r"[^a-zA-Z0-9._-]", "-", run_id)
    branch = f"pilot/{safe_run}/{task.id}"
    worktree = STATE_ROOT / safe_run / "worktrees" / task.id
    worktree.parent.mkdir(parents=True, exist_ok=True)
    actual_base = run(["git", "rev-parse", integration_branch])
    fingerprint = task_fingerprint(task, actual_base, input_digest)
    completions_path = STATE_ROOT / "completions.json"
    if completions_path.exists():
        completions = json.loads(completions_path.read_text(encoding="utf-8"))
        prior = completions.get(fingerprint)
        if prior:
            return {**prior, "status": "deduplicated", "fingerprint": fingerprint}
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
    output_dir.mkdir(parents=True, exist_ok=True)
    prompt = prompt_for(task, dependency_handoffs, input_manifest, output_dir)
    for attempt in range(1, max_attempts + 1):
        if output.exists():
            output.unlink()
        cmd = codex_command([
            "exec", "--json", "--sandbox", "workspace-write", "--approve-for-me", "--ephemeral", "-C", str(worktree),
            "-o", str(output), prompt,
        ])
        agent_env = os.environ.copy()
        agent_env["PILOT_OUTPUT_DIR"] = str(output_dir)
        completed = subprocess.run(cmd, text=True, capture_output=True, check=False, env=agent_env)
        if completed.returncode == 0:
            if not output.is_file() or not output.read_text(encoding="utf-8").strip():
                completed = subprocess.CompletedProcess(
                    cmd, 1, completed.stdout, "Codex returned success without a handoff file"
                )
                continue
            handoff_text = output.read_text(encoding="utf-8")
            handoff_temporary = persisted_handoff.with_suffix(".md.tmp")
            handoff_temporary.parent.mkdir(parents=True, exist_ok=True)
            handoff_temporary.write_text(handoff_text, encoding="utf-8")
            os.replace(handoff_temporary, persisted_handoff)
            write_json_atomic(task_checkpoint, {
                "task": task.id, "status": "handoff_saved", "branch": branch,
                "fingerprint": fingerprint, "attempts": attempt,
                "output_dir": str(output_dir),
            })
            output.unlink()
            commit_agent_changes(worktree, task)
            write_json_atomic(task_checkpoint, {
                "task": task.id, "status": "complete", "branch": branch,
                "fingerprint": fingerprint, "attempts": attempt,
                "output_dir": str(output_dir),
            })
            result = {
                "task": task.id, "status": "complete", "branch": branch,
                "fingerprint": fingerprint, "attempts": attempt,
                "handoff": str(persisted_handoff), "output_dir": str(output_dir),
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
    ready = {task_id for wave in plan for task_id in wave["ready"]}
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

    for wave in levels(tasks):
        eligible = [
            task for task in wave
            if task.id in ready
            and task_states.get(task.id, {}).get("status") not in {"complete", "deduplicated"}
            and set(task.depends_on) <= set(handoffs)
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
            futures = {
                pool.submit(
                    execute_task, task, run_id, base_sha, integration_branch,
                    {
                        **{dep: handoffs[dep] for dep in task.depends_on},
                        **({"existing_stage_checkpoint": inputs["stage_handoffs"][task.id]["path"]}
                           if task.id in inputs.get("stage_handoffs", {})
                           and inputs["stage_handoffs"][task.id]["status"] == "resumable" else {}),
                    },
                    str((ROOT / inputs["manifest"]).resolve()) if inputs["manifest"] else "",
                    inputs["input_digest"], config,
                ): task for task in eligible
            }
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
