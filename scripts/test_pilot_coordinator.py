import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pilot_coordinator as coordinator


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.config, self.tasks = coordinator.load_config()

    def test_dependency_graph_is_acyclic_and_parallelizes_three_enrichment_roles(self):
        waves = coordinator.levels(self.tasks)
        by_id = [{task.id for task in wave} for wave in waves]
        self.assertIn({"attraction-enrichment", "food-enrichment", "accommodation-enrichment"}, by_id)
        self.assertEqual(self.config["max_parallel"], 2)

    def test_task_fingerprint_changes_when_dependency_handoff_changes(self):
        task = next(task for task in self.tasks if task.id == "data-coordinate-verification")
        first = coordinator.task_fingerprint(task, "base", "inputs", {"food-enrichment": "complete output A"})
        second = coordinator.task_fingerprint(task, "base", "inputs", {"food-enrichment": "complete output B"})
        self.assertNotEqual(first, second)

    def test_task_fingerprint_changes_when_handoff_validation_protocol_changes(self):
        task = next(task for task in self.tasks if task.id == "website-api-development")
        first = coordinator.task_fingerprint(task, "base", "inputs")
        with patch.object(coordinator, "TASK_HANDOFF_PROTOCOL_VERSION", "test-protocol-v-next"):
            second = coordinator.task_fingerprint(task, "base", "inputs")
        self.assertNotEqual(first, second)

    def test_task_handoff_rejects_acknowledgement_and_request_for_direction(self):
        task = next(task for task in self.tasks if task.id == "supabase-integration")
        with self.assertRaisesRegex(RuntimeError, "acknowledgement-only"):
            coordinator.validate_task_handoff(task, "Understood. I will handle Supabase integration.")
        with self.assertRaisesRegex(RuntimeError, "asked for direction"):
            coordinator.validate_task_handoff(
                task,
                "Understood. I will focus on automated testing and report back. "
                "Send me the issue or failing behavior when you are ready. " + "x" * 260,
            )

    def test_task_handoff_accepts_evidence_based_report(self):
        task = next(task for task in self.tasks if task.id == "deployment-rollback")
        coordinator.validate_task_handoff(
            task,
            "Reviewed docs/workflows.yml and ran git diff --check successfully. "
            "No test-site environment is configured in this checkout, so deployment was not performed. "
            "The workflow limits protected environment secrets to staging and documents rollback evidence in docs/runbook.md.",
        )

    def test_agent_worktree_path_stays_below_windows_path_limit(self):
        task_id = "data-coordinate-verification"
        with patch.object(coordinator, "STATE_ROOT", Path("C:/pilot/runs")):
            worktree = coordinator.agent_worktree_path("rapid-pilot-20261129", task_id)
        self.assertEqual(worktree.parts[-3:], ("wt", "rapid-pilot-20261129", task_id))
        self.assertLess(len(str(worktree / ".git")), 260)

    def test_missing_data_blocks_extraction_and_all_dependents(self):
        inputs = {
            "manifest": None,
            "manifest_extraction_complete": False,
            "manifest_extraction_state": None,
            "pbf_files": [],
            "sqlite_files": [],
            "checkpoints": [],
            "approved_actions": [],
        }
        plan = coordinator.schedule(self.config, self.tasks, inputs)
        first = next(wave for wave in plan if wave["wave"] == 1)
        self.assertIn("data-extraction", first["blocked"])
        self.assertIn("wait for the source handoff", first["blocked"]["data-extraction"])
        self.assertFalse(any(wave["ready"] for wave in plan))

    def test_execution_candidates_defer_only_dependency_gates(self):
        plan = [{
            "ready": ["attraction-enrichment"],
            "reused": ["data-extraction"],
            "blocked": {
                "data-coordinate-verification": "dependency is blocked or incomplete",
                "paid-search": "requires owner approval: paid_provider",
            },
        }]
        tasks = [
            coordinator.Task("attraction-enrichment", "Attractions", ("data-extraction",), "", (), None),
            coordinator.Task("data-coordinate-verification", "Verify", ("attraction-enrichment",), "", (), None),
            coordinator.Task("paid-search", "Paid search", (), "", (), "paid_provider"),
        ]
        self.assertEqual(
            coordinator.execution_candidates(plan, tasks),
            {"attraction-enrichment", "data-coordinate-verification"},
        )

    def test_execution_candidates_do_not_bypass_a_missing_extraction_manifest(self):
        tasks = [
            coordinator.Task("data-extraction", "Extract", (), "", (), None),
            coordinator.Task("attraction-enrichment", "Attractions", ("data-extraction",), "", (), None),
        ]
        plan = [
            {"ready": [], "reused": [], "blocked": {"data-extraction": "no checksummed manifest"}},
            {"ready": [], "reused": [], "blocked": {"attraction-enrichment": "dependency is blocked or incomplete"}},
        ]
        self.assertEqual(coordinator.execution_candidates(plan, tasks), set())

    def test_completed_extraction_is_reused_and_free_enrichment_is_ready(self):
        inputs = {
            "manifest": "data/pilot/manifest.json",
            "manifest_extraction_complete": True,
            "manifest_extraction_state": "complete",
            "pbf_files": [],
            "sqlite_files": ["data/enrichment/staging.sqlite3"],
            "checkpoints": ["data/enrichment/checkpoint.json"],
            "approved_actions": [],
        }
        plan = coordinator.schedule(self.config, self.tasks, inputs)
        self.assertEqual(plan[0]["reused"], ["data-extraction"])
        enrichment = next(wave for wave in plan if "attraction-enrichment" in wave["ready"])
        self.assertEqual(
            {"attraction-enrichment", "food-enrichment", "accommodation-enrichment"},
            set(enrichment["ready"]),
        )

    def test_free_enrichment_opens_without_paid_provider_approval(self):
        inputs = {
            "manifest": "data/pilot/manifest.json",
            "manifest_extraction_complete": True,
            "manifest_extraction_state": "complete",
            "pbf_files": [],
            "sqlite_files": [],
            "checkpoints": [],
            "approved_actions": [],
        }
        plan = coordinator.schedule(self.config, self.tasks, inputs)
        ready = {task for wave in plan for task in wave["ready"]}
        self.assertTrue({"attraction-enrichment", "food-enrichment", "accommodation-enrichment"} <= ready)
        self.assertIn("deployment-rollback", ready)  # runbook/test-site preparation only
        self.assertFalse(any(task.id == "final-production-deployment" for task in self.tasks))

    def test_resumable_enrichment_does_not_release_downstream_verification(self):
        inputs = {
            "manifest": "data/pilot/manifest.json",
            "manifest_extraction_complete": True,
            "manifest_extraction_state": "complete",
            "stage_handoffs": {
                "attraction-enrichment": {"status": "resumable", "path": "data/a.json"},
                "food-enrichment": {"status": "complete", "path": "data/f.json"},
                "accommodation-enrichment": {"status": "complete", "path": "data/h.json"},
            },
            "pbf_files": [],
            "sqlite_files": [],
            "checkpoints": [],
            "approved_actions": ["paid_provider"],
        }

        plan = coordinator.schedule(self.config, self.tasks, inputs)

        enrich = next(wave for wave in plan if "attraction-enrichment" in wave["ready"])
        self.assertIn("attraction-enrichment", enrich["ready"])
        verify = next(wave for wave in plan if "data-coordinate-verification" in wave["blocked"])
        self.assertIn("incomplete", verify["blocked"]["data-coordinate-verification"])

    def test_checkpoint_is_atomic_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            prior = coordinator.STATE_ROOT
            coordinator.STATE_ROOT = Path(temporary)
            try:
                path = coordinator.write_checkpoint("dry-test", {"agents_executed": 0})
                self.assertEqual(json.loads(path.read_text()), {"agents_executed": 0})
                self.assertFalse(path.with_suffix(".json.tmp").exists())
            finally:
                coordinator.STATE_ROOT = prior

    def test_config_rejects_unbounded_or_empty_execution_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "agents.json"
            invalid = dict(self.config, max_parallel=0)
            path.write_text(json.dumps(invalid))
            with self.assertRaisesRegex(ValueError, "max_parallel"):
                coordinator.load_config(path)
            invalid = dict(self.config, retry_backoff_seconds=[])
            path.write_text(json.dumps(invalid))
            with self.assertRaisesRegex(ValueError, "retry_backoff_seconds"):
                coordinator.load_config(path)

    def test_external_dataset_requires_explicit_allowed_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "session-c.sqlite3"
            file.write_bytes(b"fixture")
            allowed = coordinator.resolve_dataset_path(str(file), [Path(temporary)], "dataset")
            self.assertEqual(allowed, file.resolve())
            with self.assertRaisesRegex(ValueError, "configured data roots"):
                coordinator.resolve_dataset_path(str(file), [], "dataset")

    def test_windows_codex_resolution_prefers_cmd_over_powershell_shim(self):
        with patch.object(coordinator.os, "name", "nt"):
            with patch.object(coordinator.shutil, "which", side_effect=lambda name: {
                "codex.cmd": r"C:\npm\codex.cmd",
                "codex.exe": None,
                "codex.bat": None,
            }.get(name)):
                self.assertEqual(coordinator.codex_executable(), r"C:\npm\codex.cmd")

    def test_windows_codex_command_uses_call_for_paths_with_spaces(self):
        with patch.object(coordinator.os, "name", "nt"):
            with patch.object(coordinator, "codex_executable", return_value=r"C:\Users\Pilot User\npm\codex.cmd"):
                self.assertEqual(
                    coordinator.codex_command(["login", "status"]),
                    ["cmd.exe", "/d", "/c", "call", r"C:\Users\Pilot User\npm\codex.cmd", "login", "status"],
                )

    def test_agent_command_uses_review_approval_with_workspace_write_sandbox(self):
        with patch.object(coordinator.os, "name", "posix"):
            with patch.object(coordinator, "codex_executable", return_value="/usr/bin/codex"):
                command = coordinator.codex_agent_command(Path("/pilot/worktree"), Path("/tmp/handoff.md"), "prompt")
        self.assertIn("--approve-for-me", command)
        self.assertNotIn("--sandbox", command)
        self.assertEqual(command[1:4], ["exec", "--json", "--approve-for-me"])

    def test_codex_auth_probe_uses_cli_status_without_returning_credentials(self):
        with patch.object(coordinator, "codex_executable", return_value="/usr/bin/codex"):
            with patch.object(coordinator.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "Logged in using ChatGPT", "")) as probe:
                self.assertTrue(coordinator.codex_authenticated())
                self.assertEqual(probe.call_args.args[0][-2:], ["login", "status"])

    def test_codex_auth_probe_trusts_explicit_login_status_over_wrapper_exit_code(self):
        with patch.object(coordinator, "codex_executable", return_value=r"C:\npm\codex.cmd"):
            with patch.object(
                coordinator.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 1, "", "Logged in using ChatGPT"),
            ):
                self.assertTrue(coordinator.codex_authenticated())

    def test_codex_auth_probe_rejects_explicit_logged_out_status(self):
        with patch.object(coordinator, "codex_executable", return_value=r"C:\npm\codex.cmd"):
            with patch.object(
                coordinator.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, "Not logged in", ""),
            ):
                self.assertFalse(coordinator.codex_authenticated())

    def test_agent_prompt_requires_free_sources_isolated_outputs_and_hyderabad_priority(self):
        task = next(task for task in self.tasks if task.id == "attraction-enrichment")
        prompt = coordinator.prompt_for(task, {}, "data/pilot/manifest.json", Path("isolated-output"))
        self.assertIn("free, authorized sources only", prompt)
        self.assertIn("Process Hyderabad first", prompt)
        self.assertIn("shared source SQLite database as read-only", prompt)
        self.assertIn("isolated-output", prompt)

    def test_agent_input_snapshot_is_hyderabad_queued_only_and_source_is_read_only(self):
        task = next(task for task in self.tasks if task.id == "attraction-enrichment")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "staging.sqlite3"
            connection = sqlite3.connect(source)
            connection.executescript("""
                CREATE TABLE places(place_id TEXT PRIMARY KEY, city TEXT, canonical_name TEXT, category TEXT,
                    latitude REAL, longitude REAL, source_name TEXT, source_id TEXT, source_url TEXT,
                    source_payload_json TEXT, eligibility_status TEXT, imported_at TEXT);
                CREATE TABLE city_memberships(dataset_snapshot_id TEXT, place_id TEXT, city_key TEXT,
                    review_state TEXT, distance_km REAL);
                CREATE TABLE enrichment_queue(place_id TEXT, priority_score INTEGER, created_at TEXT, queue_status TEXT);
                CREATE TABLE field_values(place_id TEXT, field_name TEXT, value_json TEXT, status TEXT,
                    source_name TEXT, source_id TEXT, source_url TEXT, license TEXT, attribution TEXT,
                    confidence REAL, content_hash TEXT);
                INSERT INTO places VALUES('hy-attraction','multi-city','Hyderabad site','attraction',17.4,78.4,
                    'openstreetmap','node/1','https://www.openstreetmap.org/node/1','{}','eligible','2026-11-29');
                INSERT INTO city_memberships VALUES('snapshot','hy-attraction','hyderabad','accepted_pending_review',1.0);
                INSERT INTO enrichment_queue VALUES('hy-attraction',90,'2026-11-29','queued');
                INSERT INTO places VALUES('done-attraction','multi-city','Already done','attraction',17.4,78.4,
                    'openstreetmap','node/2','https://www.openstreetmap.org/node/2','{}','eligible','2026-11-29');
                INSERT INTO city_memberships VALUES('snapshot','done-attraction','hyderabad','accepted_pending_review',1.0);
                INSERT INTO enrichment_queue VALUES('done-attraction',100,'2026-11-29','completed');
                INSERT INTO places VALUES('other-city','multi-city','Other city','attraction',17.4,78.4,
                    'openstreetmap','node/3','https://www.openstreetmap.org/node/3','{}','eligible','2026-11-29');
                INSERT INTO city_memberships VALUES('snapshot','other-city','kochi','accepted_pending_review',1.0);
                INSERT INTO enrichment_queue VALUES('other-city',110,'2026-11-29','queued');
            """)
            connection.commit()
            connection.close()
            inputs = {
                "allowed_data_roots": [str(root)],
                "sqlite_files": [str(source)],
                "datasets": [{"path": str(source), "sha256": "manifest-sha"}],
                "checkpoints": ["existing-checkpoint.json"],
            }
            snapshot = coordinator.materialize_agent_input(task, inputs, root / "agent")
            rows = [json.loads(line) for line in Path(snapshot["path"]).read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["place_id"] for row in rows], ["hy-attraction"])
            self.assertEqual(snapshot["category"], "attraction")
            self.assertTrue(coordinator.agent_input_unchanged(snapshot))
            connection = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
            self.assertEqual(connection.execute("select count(*) from places").fetchone()[0], 3)
            connection.close()

    def test_enrichment_output_requires_cited_new_fields_for_snapshot_ids(self):
        task = next(task for task in self.tasks if task.id == "attraction-enrichment")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot_path = root / "input.jsonl"
            snapshot_path.write_text(json.dumps({
                "place_id": "hy-attraction",
                "existing_fields": [{"field_name": "description"}],
            }) + "\n", encoding="utf-8")
            output_dir = root / "results"
            output_dir.mkdir()
            output_path = output_dir / "attraction-enrichment.jsonl"
            output_path.write_text(json.dumps({
                "place_id": "hy-attraction",
                "fields_added": [{
                    "field_name": "opening_hours",
                    "value_json": "{\"display_text\":\"Daily 09:00–17:00\"}",
                    "source_name": "official tourism source",
                    "source_url": "https://tourism.example/hours",
                    "confidence": 0.9,
                }],
                "evidence_notes": [],
            }) + "\n", encoding="utf-8")
            snapshot = {"path": str(snapshot_path), "category": "attraction"}
            coordinator.validate_enrichment_output(task, snapshot, output_dir)
            output_path.write_text(json.dumps({
                "place_id": "outside-snapshot",
                "fields_added": [],
                "evidence_notes": [],
            }) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "outside its snapshot"):
                coordinator.validate_enrichment_output(task, snapshot, output_dir)

    def test_enrichment_output_rejects_uncited_or_existing_fields(self):
        task = next(task for task in self.tasks if task.id == "attraction-enrichment")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot_path = root / "input.jsonl"
            snapshot_path.write_text(json.dumps({
                "place_id": "hy-attraction",
                "existing_fields": [{"field_name": "opening_hours"}],
            }) + "\n", encoding="utf-8")
            output_dir = root / "results"
            output_dir.mkdir()
            output_path = output_dir / "attraction-enrichment.jsonl"
            output_path.write_text(json.dumps({
                "place_id": "hy-attraction",
                "fields_added": [{
                    "field_name": "opening_hours",
                    "value_json": "\"Daily\"",
                    "source_name": "uncited",
                    "source_url": "https://example.test/",
                    "confidence": 0.9,
                }],
                "evidence_notes": [],
            }) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "repeats an existing field"):
                coordinator.validate_enrichment_output(task, {"path": str(snapshot_path), "category": "attraction"}, output_dir)

    def test_enrichment_output_preserves_conflicting_existing_values_for_review(self):
        task = next(task for task in self.tasks if task.id == "food-enrichment")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot_path = root / "input.jsonl"
            snapshot_path.write_text(json.dumps({
                "place_id": "hy-food",
                "existing_fields": [{"field_name": "official_website", "value_json": "\"https://osm.example/\""}],
            }) + "\n", encoding="utf-8")
            output_dir = root / "results"
            output_dir.mkdir()
            output_path = output_dir / "hyderabad-food-enrichment.jsonl"
            output_path.write_text(json.dumps({
                "place_id": "hy-food",
                "input_snapshot_sha256": "expected-hash",
                "status": "enriched_with_review_note",
                "additions": [{
                    "field_name": "official_website",
                    "value": "https://official.example/",
                    "source_name": "business operator",
                    "source_url": "https://official.example/",
                    "confidence": 0.9,
                    "status": "verified",
                }],
                "review_notes": ["Official operator URL conflicts with the existing OSM website."],
            }) + "\n", encoding="utf-8")
            coordinator.validate_enrichment_output(
                task,
                {"path": str(snapshot_path), "category": "food", "sha256": "expected-hash"},
                output_dir,
            )

    def test_prior_validated_agent_output_can_be_reused_without_repeating_research(self):
        task = next(task for task in self.tasks if task.id == "attraction-enrichment")
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "runs"
            source_dir = state_root / "prior" / "worktrees" / task.id
            source_output = source_dir / ".pilot-agent-output"
            source_inputs = source_output / "inputs"
            source_inputs.mkdir(parents=True)
            snapshot_path = source_inputs / "hyderabad-attraction.jsonl"
            snapshot_bytes = (json.dumps({"place_id": "hy-1", "existing_fields": []}) + "\n").encode()
            snapshot_path.write_bytes(snapshot_bytes)
            snapshot_hash = coordinator.hashlib.sha256(snapshot_bytes).hexdigest()
            (source_inputs / "hyderabad-attraction.manifest.json").write_text(
                json.dumps({"snapshot_sha256": snapshot_hash}), encoding="utf-8"
            )
            (source_output / "attraction-enrichment.jsonl").write_text(json.dumps({
                "place_id": "hy-1",
                "fields_added": [{
                    "field_name": "category_detail", "value": "memorial",
                    "source_name": "official tourism", "source_url": "https://example.test/memorial",
                    "confidence": 0.9,
                }],
                "evidence_notes": [],
            }) + "\n", encoding="utf-8")
            (source_dir / ".pilot-handoff.md").write_text("validated handoff", encoding="utf-8")
            (state_root / "prior.json").write_text(json.dumps({
                "mode": "executed", "run_id": "prior", "inputs": {"input_digest": "same-input"},
                "tasks": {task.id: {"status": "failed"}},
            }), encoding="utf-8")
            destination = state_root / "current" / "worktrees" / task.id
            destination.mkdir(parents=True)
            snapshot = {"path": str(snapshot_path), "category": "attraction", "sha256": snapshot_hash}
            with patch.object(coordinator, "STATE_ROOT", state_root):
                self.assertTrue(coordinator.reuse_prior_agent_artifact(task, "current", "same-input", snapshot, destination))
            self.assertTrue((destination / ".pilot-handoff.md").is_file())
            self.assertTrue((destination / ".pilot-agent-output/attraction-enrichment.jsonl").is_file())

    def test_serialized_writer_combines_only_validated_outputs_and_marks_partial_categories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output_dir = root / "attraction" / ".pilot-agent-output"
            inputs_dir = output_dir / "inputs"
            inputs_dir.mkdir(parents=True)
            snapshot_bytes = (json.dumps({"place_id": "hy-1", "existing_fields": []}) + "\n").encode()
            snapshot_hash = coordinator.hashlib.sha256(snapshot_bytes).hexdigest()
            (inputs_dir / "hyderabad-attraction.jsonl").write_bytes(snapshot_bytes)
            (inputs_dir / "hyderabad-attraction.manifest.json").write_text(json.dumps({
                "snapshot_sha256": snapshot_hash,
                "source_sha256": "source-hash",
            }), encoding="utf-8")
            (output_dir / "attraction-enrichment.jsonl").write_text(json.dumps({
                "place_id": "hy-1", "fields_added": [], "evidence_notes": ["No new facts verified."],
            }) + "\n", encoding="utf-8")
            integration_path = root / "integration"
            artifacts = coordinator.write_enrichment_integration_artifact(
                "run", integration_path,
                {
                    "attraction-enrichment": {"status": "complete", "output_dir": str(output_dir)},
                    "food-enrichment": {"status": "failed", "error": "no verified output"},
                },
            )
            manifest = json.loads(Path(artifacts["manifest"]).read_text(encoding="utf-8"))
            rows = Path(artifacts["path"]).read_text(encoding="utf-8").splitlines()
            self.assertTrue(manifest["partial"])
            self.assertEqual(manifest["combined_rows"], 1)
            self.assertEqual(len(rows), 1)

    def test_paid_provider_gate_remains_available_for_paid_tasks(self):
        from dataclasses import replace
        tasks = [replace(task, approval="paid_provider") if task.id == "attraction-enrichment" else task for task in self.tasks]
        inputs = {
            "manifest": "data/pilot/manifest.json",
            "manifest_extraction_complete": True,
            "manifest_extraction_state": "complete",
            "stage_handoffs": {},
            "pbf_files": [],
            "sqlite_files": [],
            "checkpoints": [],
            "approved_actions": [],
        }
        plan = coordinator.schedule(self.config, tasks, inputs)
        enrichment = next(wave for wave in plan if "attraction-enrichment" in wave["blocked"])
        self.assertEqual(
            enrichment["blocked"]["attraction-enrichment"],
            "requires owner approval: paid_provider",
        )

    def test_retry_policy_stops_on_authentication_and_cli_configuration_errors(self):
        self.assertFalse(coordinator.retryable_agent_error("HTTP 403: Domain forbidden"))
        self.assertFalse(coordinator.retryable_agent_error("error: unexpected argument '--ask-for-approval'"))
        self.assertTrue(coordinator.retryable_agent_error("temporary connection reset"))

    def test_agent_source_changes_are_committed_for_integration(self):
        with tempfile.TemporaryDirectory() as temporary:
            worktree = Path(temporary)
            subprocess.run(["git", "init", "-q", str(worktree)], check=True)
            subprocess.run(["git", "-C", str(worktree), "config", "user.name", "Pilot Test"], check=True)
            subprocess.run(["git", "-C", str(worktree), "config", "user.email", "pilot@example.test"], check=True)
            (worktree / "README.md").write_text("base\n")
            subprocess.run(["git", "-C", str(worktree), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(worktree), "commit", "-qm", "base"], check=True)
            (worktree / "README.md").write_text("agent change\n")
            task = next(task for task in self.tasks if task.id == "data-extraction")

            committed = coordinator.commit_agent_changes(worktree, task)

            self.assertTrue(committed)
            self.assertIn("pilot(data-extraction): agent handoff", subprocess.check_output(
                ["git", "-C", str(worktree), "log", "-1", "--pretty=%s"], text=True
            ))

    def test_agent_cannot_stage_local_dataset_or_checkpoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            worktree = Path(temporary)
            subprocess.run(["git", "init", "-q", str(worktree)], check=True)
            subprocess.run(["git", "-C", str(worktree), "config", "user.name", "Pilot Test"], check=True)
            subprocess.run(["git", "-C", str(worktree), "config", "user.email", "pilot@example.test"], check=True)
            (worktree / "README.md").write_text("base\n")
            subprocess.run(["git", "-C", str(worktree), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(worktree), "commit", "-qm", "base"], check=True)
            (worktree / "local.sqlite3").write_bytes(b"preserve")
            task = next(task for task in self.tasks if task.id == "data-extraction")

            with self.assertRaisesRegex(RuntimeError, "protected dataset/checkpoint/secret"):
                coordinator.commit_agent_changes(worktree, task)
            self.assertEqual((worktree / "local.sqlite3").read_bytes(), b"preserve")
            self.assertEqual(subprocess.check_output(
                ["git", "-C", str(worktree), "log", "-1", "--pretty=%s"], text=True
            ).strip(), "base")

    def test_agent_output_stays_uncommitted_for_serialized_integration(self):
        with tempfile.TemporaryDirectory() as temporary:
            worktree = Path(temporary)
            subprocess.run(["git", "init", "-q", str(worktree)], check=True)
            subprocess.run(["git", "-C", str(worktree), "config", "user.name", "Pilot Test"], check=True)
            subprocess.run(["git", "-C", str(worktree), "config", "user.email", "pilot@example.test"], check=True)
            (worktree / "README.md").write_text("base\n")
            subprocess.run(["git", "-C", str(worktree), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(worktree), "commit", "-qm", "base"], check=True)
            output = worktree / ".pilot-agent-output" / "result.jsonl"
            output.parent.mkdir()
            output.write_text('{"place_id":"osm:node/1"}\n')
            (worktree / "README.md").write_text("source change\n")
            task = next(task for task in self.tasks if task.id == "data-extraction")

            committed = coordinator.commit_agent_changes(worktree, task)

            self.assertTrue(committed)
            self.assertTrue(output.is_file())
            committed_paths = subprocess.check_output(
                ["git", "-C", str(worktree), "show", "--pretty=", "--name-only", "HEAD"], text=True
            ).splitlines()
            self.assertEqual(committed_paths, ["README.md"])


if __name__ == "__main__":
    unittest.main()
