# Rapid pilot capability map

This describes what the current checkout actually does. A workflow being present does not mean it has run against a connected staging or Cloudflare account.

| Capability | Implemented here | Boundary |
| --- | --- | --- |
| Staging import | `pilot-ci.yml` can automatically import the curated Hyderabad city row on `staging/**` pushes, or on explicit dispatch. It verifies the Supabase project ref and checks the resulting row. | This is not a PBF/SQLite tourism-record importer. No staging database credentials are present in this checkout. |
| Failure repair | The coordinator has a bug-fixing role after test/review, with at most the configured repair attempts plus the first attempt. CLI/auth/policy failures are terminal and are not retried. | `pilot-ci.yml` does not automatically start Codex to repair a failed hosted run. The coordinator needs a working authenticated Codex runtime. |
| Automatic deployment | The `main` collector deploy workflow is a non-deploying dispatch stub. Localise's existing Hyderabad pilot workflow supports a protected test deployment when manually dispatched from its development branch. | No automatic deployment from this PR or from `main` is enabled. There is no test-site Cloudflare environment configured here. |
| Rollback | The existing Session A Hyderabad pilot deployment workflow includes post-deploy smoke checks and rollback handling. Wrangler supports version rollback for a configured Worker. | This collector's current default workflow does not deploy or automatically roll back a Worker. No deployment was run in this task. |

The test fixture run in this environment uses actual Codex subagents through the Codex collaboration runtime. The standalone Codex CLI reports an authenticated ChatGPT login, but agent API traffic from this environment receives `403 Domain forbidden`; hosted CI therefore only runs deterministic checks and does not attempt model-driven repair.
