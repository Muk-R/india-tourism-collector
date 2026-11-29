# India Tourism Collector

Cloudflare Worker + Supabase ingestion backend for discovering tourist places around Indian cities using OpenStreetMap, Wikidata, and Wikipedia.

## Pilot behavior

- Collection is manual. No cron trigger is enabled.
- Discovery stores up to 100 OSM and 100 Wikidata candidates per city in `tourism_collection_items`.
- Each Worker request claims and processes at most five queue items.
- Items have retry state and are claimed atomically. A Worker interrupted for more than ten minutes can have its items reclaimed.
- Repeated discovery is idempotent for a city/source/source ID. Existing place, source, and city-link upserts also prevent duplicate records.
- New places stay `pending` until an administrator approves them.
- Candidate image URLs are kept inside admin-only Wikipedia source metadata. `tourism_places.image_url` remains empty until a person verifies and approves the image licence.
- The relevance score reflects source completeness; it is not a review score or rating.

## Contents

- `supabase/schema.sql`: application tables, RLS, deduplication RPCs, queue table, and atomic queue claim RPC.
- `worker/src/index.ts`: discovery, bounded queue processing, review endpoints, public read endpoints.
- `worker/wrangler.toml`: Worker configuration. Add a real contact email to `USER_AGENT` before deployment.
- `scripts/seed_cities.py`: imports GeoNames cities or a curated CSV. It reads `SUPABASE_URL` and `SUPABASE_SECRET_KEY` from the environment.
- `scripts/run_batch.py`: sequentially calls the Worker in small batches.
- `scripts/pilot_coordinator.py`: dependency-aware specialist task graph and resumable Codex worktree runner.

## Rapid pilot coordination

Configure `.codex/setup.sh` as the Codex Cloud environment setup command for this repository. It installs the pinned gstack revision into `$CODEX_HOME/vendor/gstack`, registers the Codex skills on each fresh environment, and uses an available system Chromium through gstack's supported `GSTACK_CHROMIUM_PATH` override. It skips the Playwright CDN bootstrap. Set `GSTACK_CHROMIUM_PATH` in the environment to the system browser path if agent shells do not inherit the startup command's export.

The current cloud-environment control does not expose a way to change its setup command, so this repository-side setup script is ready but must be selected once in the Codex Cloud environment settings. The gstack bootstrap was executed in a fresh `HOME`/`CODEX_HOME`; all four required skills were present afterward. Chromium is available in the current image and browser testing also has a GitHub Actions installation path.

Use the coordinator without external side effects first:

```sh
python scripts/pilot_coordinator.py plan
python scripts/pilot_coordinator.py dry-run --run-id pilot-preflight
```

The dry run inventories PBF/SQLite/checkpoint files and gstack skill registrations, writes a JSON checkpoint under `.pilot/runs/`, and shows blocked dependencies. It never claims to run agents. To launch real specialist agents, use `python scripts/pilot_coordinator.py run` with the authenticated `codex` CLI and set `PILOT_ALLOW_PROVIDER_USAGE=1` only after approving provider usage. Each specialist gets its own `pilot/<run>/<agent>` branch and Git worktree; independent work runs in parallel, handoffs are checkpointed, duplicate task/input/base fingerprints are skipped, and bug repair is bounded to two retries after the first attempt.

The task graph explicitly reuses a manifest whose extraction status is `complete`. It starts/resumes extraction only from `data/pilot/manifest.json` with an explicit `pending`, `in_progress`, or `resumable` state and verified SHA-256 dataset entries. A manifest has a non-empty `datasets` array (`path`, `sha256` per file), an `extraction.status`, and optional `stages` entries keyed by task ID. A `resumable` or `complete` stage also needs a repository path or explicitly allowed external `handoff_path` and matching `sha256`. External paths must be under `.pilot/allowed-data-roots.json` or `PILOT_ALLOWED_DATA_ROOTS`. Existing PBF, SQLite, or checkpoint files without that manifest block extraction so the coordinator cannot accidentally repeat work. Production writes, destructive work, paid providers, and final production deployment remain approval-gated; Codex agents are also instructed not to perform production actions. A local owner approval file can be supplied via `PILOT_APPROVAL_FILE` with `{"approved_actions":["paid_provider"]}` to release enrichment agents. No current production approval is present.

On the Windows PC that holds Sessions B/C, connect those existing files without copying them:

```powershell
Set-Location C:\path\to\india-tourism-collector
.\scripts\connect-existing-sessions.ps1 -SessionBRoot 'C:\path\to\dev\session-b-multicity' -SessionCRoot 'C:\path\to\dev\session-c-enrichment'
```

The script hashes files in place, writes only small ignored pointer manifests under `data/pilot/` and `.pilot/`, and runs a coordinator dry run. It records the existing Session B extraction as complete and Session C enrichment stages as resumable from the discovered database/checkpoint index. Do not point it at a repository to which the source session files should be committed; the manifest contains absolute local paths.

`Rapid pilot CI` runs coordinator checks, Worker typechecking, and a real Chromium health-route smoke test in GitHub Actions. The Worker package pins pnpm `11.25.0` in `packageManager`; CI uses the same exact pnpm release and keeps `--frozen-lockfile`. The checked-in workspace config uses pnpm 11 fields, which pnpm 9 rejected as `packages field missing or empty`. System Chromium was available in this environment; the Playwright CDN returned 403, so CI installs its own pinned Playwright Chromium. An optional staging-city import runs only from `staging/**` pushes or an explicit workflow dispatch, checks the staging Supabase project ref, uses staging-only secrets, performs an idempotent upsert, and checks the result. Configure the `staging` environment with `STAGING_SUPABASE_URL`, `STAGING_SUPABASE_SECRET_KEY`, and `STAGING_SUPABASE_PROJECT_REF` before enabling it.

To opt a reviewed owner-authored PR into GitHub auto-merge, the owner must apply the `pilot:merge` label and enable repository auto-merge. The workflow only requests squash auto-merge after coordinator, typecheck, and browser checks pass. The repository currently reports auto-merge disabled.

See [the session inventory](docs/pilot-session-inventory.md) before importing any external worktree or checkpoint.

## 1. Prepare Supabase

Use a separate staging Supabase project for the pilot. Run `supabase/schema.sql` in **SQL Editor → New query**. It is safe to rerun: the queue table, discovered timestamp, and claim function use idempotent DDL.

The Worker supports modern Supabase secret API keys (`sb_secret_...`) through the `apikey` header. A legacy `service_role` JWT also works and is sent as a Bearer token for compatibility. Keep either key only in server-side secrets.

## 2. Install and configure the Worker

From `worker/`:

```powershell
pnpm install
pnpm run typecheck
```

Edit `wrangler.toml` and replace the `USER_AGENT` marker with a real project contact address, for example `LocaliseTourismCollector/1.0 (mailto:you@example.com)`.

Authenticate Wrangler separately from the `cf` CLI, then upload the secrets when prompted:

```powershell
pnpm exec wrangler login
pnpm exec wrangler secret put SUPABASE_URL
pnpm exec wrangler secret put SUPABASE_SECRET_KEY
pnpm exec wrangler secret put ADMIN_TOKEN
pnpm exec wrangler deploy
```

Generate a random admin token and keep it private. Do not put it in the website or commit it. The provided `.dev.vars.example` is a template; copy it to `.dev.vars` only for local development and keep that file out of source control.

## 3. Add pilot cities

For a five-city pilot, add only Hyderabad, Mumbai, Delhi, Jaipur, and Varanasi to the staging database. You can insert them from SQL Editor or use a curated CSV with `scripts/seed_cities.py`. The GeoNames default is population based, not a tourism ranking. Review city centres and radii before collection.

## 4. Collect a city in resumable chunks

Check the city UUIDs:

```sql
select id, name, collection_status, collection_discovered_at
from public.tourism_cities
where is_enabled = true
order by name;
```

Call the Worker repeatedly for one city. The first call discovers candidates and processes at most five. Later calls continue with the next available queue items:

```powershell
$WorkerUrl = "https://YOUR-WORKER.workers.dev"
$AdminToken = "YOUR_ADMIN_TOKEN"
$CityId = "CITY_UUID"
Invoke-RestMethod -Method Post `
  -Uri "$WorkerUrl/admin/collect-city/$CityId?radiusKm=30" `
  -Headers @{ Authorization = "Bearer $AdminToken" }
```

The response includes `processed`, `remaining`, queue counts, and item errors. Call again while `remaining` is greater than zero. Failed items retry after a delay, up to three attempts. A stuck `processing` claim can be reclaimed after ten minutes.

To rediscover a city from current source data, call the same endpoint with `&rediscover=true`. This removes that city's queue rows and creates a new discovery cycle; canonical places remain protected by the existing upserts.

For a sequential run across enabled pending/processing cities, use `scripts/run_batch.py`. The `--cities-per-call` option is retained for compatibility; each request processes one five-item batch.

## 5. Review and approve places

List pending places and their source records:

```powershell
Invoke-RestMethod -Uri "$WorkerUrl/admin/review?city_id=$CityId&status=pending&limit=50" `
  -Headers @{ Authorization = "Bearer $AdminToken" }
```

After checking the name, category, coordinates, description, and source links, approve or reject a place:

```powershell
Invoke-RestMethod -Method Post `
  -Uri "$WorkerUrl/admin/review/PLACE_UUID" `
  -Headers @{ Authorization = "Bearer $AdminToken"; "Content-Type" = "application/json" } `
  -Body '{"review_status":"approved"}'
```

Use `"rejected"` to reject it. The admin token must remain out of browser code. Candidate image URLs appear only in admin source metadata; verify image author and licence before copying them into the public `image_url`, `image_author`, and `image_license` fields.

## Endpoints

- `GET /health`
- `GET /public/cities`
- `GET /public/places?city_id=CITY_UUID&limit=100` (approved places only)
- `GET /admin/stats` (Bearer `ADMIN_TOKEN`)
- `GET /admin/review?city_id=CITY_UUID&status=pending&limit=50` (Bearer `ADMIN_TOKEN`)
- `POST /admin/review/PLACE_UUID` with `{"review_status":"approved"|"rejected"}` (Bearer `ADMIN_TOKEN`)
- `POST /admin/collect-city/CITY_UUID?radiusKm=30` (Bearer `ADMIN_TOKEN`)
- `POST /admin/collect-city/CITY_UUID?radiusKm=30&rediscover=true` (start a fresh discovery cycle)
- `POST /admin/collect?radiusKm=30` (one five-item batch from the next pending/processing city)

## Attribution and limits

- OpenStreetMap: credit “© OpenStreetMap contributors” and comply with ODbL.
- Wikidata: CC0.
- Wikipedia text: CC BY-SA; attribute the article/contributors and follow share-alike requirements.
- Wikipedia image files have individual licences. The Worker stores an image candidate for administrators but does not verify its licence or author.
- GeoNames city seed: CC BY 4.0; attribute GeoNames.
- Overpass and Wikidata are shared services. Run the pilot sequentially and respect their service limits.

This package is not deployed or connected to any Cloudflare or Supabase account. The collector remains separate from the Localise website until its public API data has been reviewed.
