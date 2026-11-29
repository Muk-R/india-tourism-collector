# Rapid pilot capability map

This describes what the current checkout actually does. A workflow being present does not mean it has run against a connected staging or Cloudflare account.

| Capability | Implemented here | Boundary |
| --- | --- | --- |
| Staging import | `pilot-ci.yml` can automatically import the curated Hyderabad city row on `staging/**` pushes, or on explicit dispatch. It verifies the Supabase project ref and checks the resulting row. | This is not a PBF/SQLite tourism-record importer. No staging database credentials are present in this checkout. |
| Failure repair | The coordinator has a bug-fixing role after test/review, with at most the configured repair attempts plus the first attempt. CLI/auth/policy failures are terminal and are not retried. | `pilot-ci.yml` does not automatically start Codex to repair a failed hosted run. The coordinator needs a working authenticated Codex runtime. |
| Automatic deployment | The `main` collector deploy workflow is a non-deploying dispatch stub. Localise's existing Hyderabad pilot workflow supports a protected test deployment when manually dispatched from its development branch. | No automatic deployment from this PR or from `main` is enabled. There is no test-site Cloudflare environment configured here. |
| Rollback | The existing Session A Hyderabad pilot deployment workflow includes post-deploy smoke checks and rollback handling. Wrangler supports version rollback for a configured Worker. | This collector's current default workflow does not deploy or automatically roll back a Worker. No deployment was run in this task. |

The coordinator runtime is configured for two local agents, free-source enrichment, Hyderabad-first processing, isolated task outputs, and a serialized integration stage. Browser testing is automated by the hosted `browser-smoke` job in `pilot-ci.yml`; this checkout has no installed Worker dependencies, so that job requires a hosted workflow run. On the 2026-11-29 coordinator check, `codex.cmd login status` reported `Not logged in`, so real coordinator agents could not launch from that shell. Authenticate Codex in the execution environment before running `python scripts/pilot_coordinator.py run` with `PILOT_ALLOW_PROVIDER_USAGE=1`.
