import json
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
        self.assertEqual(self.config["max_parallel"], 5)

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

    def test_completed_extraction_is_reused_and_paid_agents_stay_gated(self):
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
        enrichment = next(wave for wave in plan if "attraction-enrichment" in wave["blocked"])
        self.assertIn("requires owner approval: paid_provider", enrichment["blocked"]["attraction-enrichment"])

    def test_paid_agent_tasks_only_open_with_explicit_approval(self):
        inputs = {
            "manifest": "data/pilot/manifest.json",
            "manifest_extraction_complete": True,
            "manifest_extraction_state": "complete",
            "pbf_files": [],
            "sqlite_files": [],
            "checkpoints": [],
            "approved_actions": ["paid_provider"],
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

    def test_codex_auth_probe_uses_cli_status_without_returning_credentials(self):
        with patch.object(coordinator, "codex_executable", return_value="/usr/bin/codex"):
            with patch.object(coordinator.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "Logged in using ChatGPT", "")) as probe:
                self.assertTrue(coordinator.codex_authenticated())
                self.assertEqual(probe.call_args.args[0][-2:], ["login", "status"])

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


if __name__ == "__main__":
    unittest.main()
