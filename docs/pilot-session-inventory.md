# Localise rapid pilot: session inventory

Inspection date: 2026-11-29

This workspace checkout is on `pilot/rapid-autonomy` based on `main` at `0f0394de60897bb137ddad906a686fbdde02f086`. The original Session A/B/C working directories are on the owner's Windows machine and are not mounted into this cloud workspace. This inventory records their available Codex thread evidence; it does not copy, reset, or regenerate their data.

## Session A — Hyderabad pilot

- Remote branch: `dev/session-a-hyderabad` (`8caba793d8aeb61928bea5986b4d226dfc1881fb` at inspection).
- Session A's release report describes an existing website-only pilot on a temporary Localise endpoint. It explicitly records no production migration or tourism-record publication. The current Localise site repository is separate/private and is not mounted in this workspace.
- The existing Session A Worker workflow already runs isolated PostgreSQL/PostGIS migrations and RLS tests, Worker tests, typecheck, dry-run, protected `hyderabad-pilot` deployment, live smoke checks, and rollback. Keep using this existing branch workflow; the new `pilot-ci.yml` is validation-only plus a staging city seed.
- Open draft PR #3 contains approved browse-only publication and isolated database checks. The PR body reports 37/37 Worker checks and 8/8 website adapter tests.
- Open PR #5 contains sanitized API diagnostics and recovery checks. Latest Session A evidence reports 59/59 Worker tests and hosted run `46232010273` passing isolated migration/RLS checks, verification, and Wrangler dry-run with deployment skipped.
- A previous live `/public/cities` 502 remains unexplained. No production release or database modification was authorized or performed. Preserve both PRs and their hosted evidence; do not merge or deploy as part of coordinator setup.

## Session B — multi-city collector

- Codex thread `Implement Multi-City Collector` reports a clean local `dev/session-b-multicity` worktree at `e958ef11d507a01a67eacef15e68efc3decc383f` at shutdown. The branch is not exposed by GitHub and its Windows worktree is not mounted here.
- Verified v13.3 intake contains 99,721 source entities and 166,724 city memberships for 150 cities. Geometry validation/filtering artifacts were preserved; the PBF was not rescanned. Session C's output batches were reconciled against the accepted 7,261-place queue, with matching canonical identities, provenance, coordinates, priorities, and memberships.
- Session B saved manifests, overlays, reports, and resume instructions; no Python or Osmium process was active at shutdown. Resume by reconciling new Session C result batches incrementally; do not repeat collection or filtering.

## Session C — enrichment

- Codex thread `Build tourism enrichment pipeline` reports a paused safe checkpoint on `dev/session-c-enrichment` at `74473f7ed37a5180653bbbb824c03f7f285c858d`.
- Its separate Windows worktree had one tracked modification and 367 untracked items. No Python enrichment process was active at shutdown.
- The preserved enrichment database was `data/enrichment/staging.sqlite3`, with an integrity check of `ok`, 1,152 cached responses, and a 7,261-place, 150-city snapshot. Regression result: 20/20 passed. Work remains incomplete and checkpointed; the next action was to recalculate eligible queues and resume from existing cache/checkpoints.
- The complete resume file and actual data are not available in this mounted checkout. Do not recreate the SQLite database, re-extract PBF data, or mark enrichment complete. Import the original worktree/checkpoint before resuming.

## Current mounted checkout

- No PBF files, tourism staging SQLite database, or extraction checkpoint are present under `data/` in this cloud checkout. The original Sessions B/C worktrees contain the preserved source/manifests and enrichment database described above, but are not mounted here.
- `data/cities-template.csv` contains the existing single Hyderabad seed row and is retained unchanged.
- GitHub exposes `main`, `dev/session-a-hyderabad`, `dev/frontend`, CI/recovery branches, and the open PR head `fix/worker-db-diagnostic-capture`. Session B and C branches are local-only at their recorded checkpoint commits.
- No session worktree or database was modified by this coordinator change.

## Localise website repository (`Muk-R/localise`)

- The private website repository has a separate `dev/session-a-hyderabad` workflow that runs website tests, deployment smoke checks, and rollback under the `hyderabad-pilot` environment. Use that existing workflow for pilot releases; this collector checkout does not contain website code.
- Its production workflow on `main` was configured to deploy on every push and its `main` branch had no protection at inspection. PR #8 (`Require approval for production deployment`) changes production deployment to manual dispatch and the `production` GitHub environment. It is open and unmerged. Configure required reviewers on that environment before merging the PR.
