import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { configuredWorkerName, selectActiveRollbackTarget, verifyRollbackTarget } from '../scripts/record-worker-baseline.mjs';
import { parseWranglerDiagnosticEvents } from '../scripts/capture-worker-diagnostics.mjs';

const root = new URL('../../', import.meta.url);

test('hosted Worker release workflow migrates isolated PostgreSQL/PostGIS before deploy', async () => {
  const workflow = await readFile(new URL('.github/workflows/deploy-tourism-worker.yml', root), 'utf8');
  const taxonomyTest = await readFile(new URL('supabase/tests/tourism_taxonomy.sql', root), 'utf8');
  const fixtures = await readFile(new URL('supabase/tests/heritage_content_fixtures.sql', root), 'utf8');
  assert.match(workflow, /postgis\/postgis:17-3\.7/);
  assert.match(workflow, /targets the Worker in Wrangler configuration/);
  assert.match(workflow, /Check the current public API before uploading a new version/);
  assert.match(workflow, /Promise\.all\(\[get\('\/health'\), get\('\/public\/cities'\)\]\)/);
  assert.match(workflow, /\/public\/places\?city_id=/);
  assert.match(workflow, /recovery_release:[\s\S]*?type: boolean[\s\S]*?default: false/);
  assert.match(workflow, /recovery_reason:[\s\S]*?required: true/);
  assert.match(workflow, /inputs\.recovery_release != true/);
  assert.match(workflow, /Confirm separately authorized recovery request/);
  assert.match(workflow, /environment: hyderabad-pilot/);
  assert.match(workflow, /wrangler deployments list --json --config wrangler\.toml --name india-tourism-collector/);
  assert.match(workflow, /wrangler tail --format json > "\$log_file" 2>&1/);
  assert.match(workflow, /diagnostic_preview:[\s\S]*?type: boolean[\s\S]*?default: false/);
  assert.match(workflow, /workflow_dispatch' && github\.ref == 'refs\/heads\/fix\/worker-db-diagnostic-capture' && inputs\.diagnostic_preview == true/);
  assert.match(workflow, /inputs\.diagnostic_preview != true && \(\(github\.ref/);
  assert.match(workflow, /inputs\.recovery_release != true && inputs\.diagnostic_preview != true/);
  assert.doesNotMatch(workflow, /wrangler tail --format json --search/);
  assert.match(workflow, /node scripts\/capture-worker-diagnostics\.mjs wait/);
  assert.match(workflow, /node scripts\/capture-worker-diagnostics\.mjs print/);
  assert.doesNotMatch(workflow, /wrangler tail --format pretty/);
  const diagnosticPreviewJob = workflow.split('  diagnostic-preview:')[1].split('  deploy:')[0];
  assert.match(diagnosticPreviewJob, /wrangler versions upload --keep-vars/);
  assert.match(diagnosticPreviewJob, /--var DB_DIAGNOSTICS_RESPONSE:true/);
  assert.match(diagnosticPreviewJob, /Make one read-only GET to the diagnostic Version URL/);
  assert.match(diagnosticPreviewJob, /Verify active traffic stayed on the captured baseline version/);
  assert.doesNotMatch(diagnosticPreviewJob, /wrangler deploy\s|wrangler rollback/);
  assert.match(workflow, /node scripts\/record-worker-baseline\.mjs/);
  assert.doesNotMatch(workflow, /CLOUDFLARE_ACCOUNT_ID:/);
  assert.doesNotMatch(workflow, /api\.cloudflare\.com\/client\/v4\/accounts\/\$\{accountId\}\/workers\/scripts/);
  assert.match(workflow, /No diagnostic tail log was created; diagnostic capture did not start\./);
  assert.match(workflow, /No request correlation ID was recorded; sanitized diagnostic output is unavailable\./);
  assert.match(workflow, /if: steps\.recovery\.outputs\.diagnostic_only != 'true' \|\| \(steps\.diagnostic_baseline\.outcome == 'success' && steps\.diagnostic_tail\.outcome == 'success'\)/);
  assert.ok(workflow.indexOf('Record the exact active deployment before diagnostic rollout') < workflow.indexOf('Start diagnostic log capture before deployment'));
  assert.ok(workflow.indexOf('Start diagnostic log capture before deployment') < workflow.indexOf('Deploy to the existing tourism pilot Worker'));
  assert.match(workflow, /https:\/\/india-tourism-collector\.promoacc123123\.workers\.dev/);
  assert.ok(workflow.indexOf('pnpm test') < workflow.indexOf('Check the current public API before uploading a new version'));
  assert.ok(workflow.indexOf('pnpm typecheck') < workflow.indexOf('Check the current public API before uploading a new version'));
  assert.ok(workflow.indexOf('Check the current public API before uploading a new version') < workflow.indexOf('Deploy to the existing tourism pilot Worker'));
  assert.match(workflow, /supabase\/migrations/);
  assert.match(workflow, /supabase\/tests\/tourism_taxonomy\.sql/);
  assert.match(workflow, /needs:\s*verify/);
  assert.match(workflow, /Roll back failed deployment/);
  assert.match(workflow, /dev\/session-b-multicity/);
  assert.match(workflow, /dev\/session-c-enrichment/);
  assert.match(taxonomyTest, /localise_taxonomy/);
  assert.match(taxonomyTest, /has_function_privilege\('anon'/);
  assert.match(taxonomyTest, /nearby_escapes|scenic_spots/);
  assert.ok(workflow.indexOf('20261128_offline_pbf_publication.sql') < workflow.indexOf('20261126143000_offline_pbf_attribution_encoding_repair.sql'));
  assert.ok(workflow.indexOf('20261126143000_offline_pbf_attribution_encoding_repair.sql') < workflow.indexOf('20261126150000_offline_pbf_wikidata_reconciliation.sql'));
  assert.ok(workflow.indexOf('20261129_tourism_taxonomy.sql') > workflow.indexOf('20261126180000_heritage_fee_encoding.sql'));
  assert.match(fixtures, /Synthetic migration fixtures for an isolated CI database only/);
  assert.match(workflow, /if \[\[ "\$migration" == 'supabase\/migrations\/20261126164621_heritage_card_content_20261126\.sql' \]\]; then[\s\S]*?psql -v ON_ERROR_STOP=1 -f supabase\/tests\/heritage_content_fixtures\.sql/);
});

test('diagnostic capture parses Wrangler JSON log envelopes and emits only allowlisted fields', () => {
  const requestId = 'a61f78ef0d388fda-IAD';
  const envelope = {
    logs: [{
      level: 'log',
      message: ['tourism_db_stage', JSON.stringify({
        request_id: requestId,
        operation: 'public_cities',
        stage: 'upstream_response',
        status: 400,
        category: 'http_error',
        code: 'PGRST204',
        secret: 'must-not-escape',
        response_body: 'private schema details',
        supabase_url: 'https://private.example.invalid',
      })],
    }],
    event: { request: { url: 'https://worker.invalid/private?token=must-not-escape' } },
  };
  const rows = parseWranglerDiagnosticEvents(`${JSON.stringify(envelope)}\n`, requestId);
  assert.deepEqual(rows, [{
    request_id: requestId,
    operation: 'public_cities',
    stage: 'upstream_response',
    category: 'http_error',
    status: 400,
    code: 'PGRST204',
  }]);
  assert.doesNotMatch(JSON.stringify(rows), /must-not-escape|private schema details|private\.example/);
});

test('diagnostic capture rejects malformed, unrelated and wrong-request tail events', () => {
  const requestId = 'a61f78ef0d388fda-IAD';
  const unrelated = { logs: [{ message: ['tourism_db_stage', JSON.stringify({ request_id: 'ffffffffffffffff-IAD', stage: 'request_failure' })] }] };
  const malformed = { logs: [{ message: ['tourism_db_stage', '{not json'] }] };
  const pretty = '[info] tourism_db_stage {"request_id":"a61f78ef0d388fda-IAD","stage":"request_failure"}';
  const expected = { logs: [{ message: ['tourism_db_stage', JSON.stringify({
    request_id: requestId, operation: 'public_cities', stage: 'request_failure', kind: 'postgrest_http', status: 400, code: 'PGRST204',
  })] }] };
  const text = [JSON.stringify(unrelated), JSON.stringify(malformed), pretty, JSON.stringify(expected)].join('\n');
  const rows = parseWranglerDiagnosticEvents(text, requestId);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].request_id, requestId);
  assert.equal(rows[0].stage, 'request_failure');
  assert.equal(rows[0].kind, 'postgrest_http');
});

test('diagnostic baseline uses the configured Worker identity without requiring an account ID variable', () => {
  const config = 'name = "india-tourism-collector"\ncompatibility_date = "2026-11-22"\n';
  assert.equal(configuredWorkerName(config), 'india-tourism-collector');
  assert.equal(configuredWorkerName('name = "different-worker"\n'), 'different-worker');
});

test('diagnostic baseline pins the latest single 100 percent Worker version', () => {
  const deployments = [
    { id: 'older-deployment', created_on: '2026-11-26T12:00:00Z', versions: [{ version_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', percentage: 100 }] },
    { id: 'latest-deployment', created_on: '2026-11-27T12:00:00Z', versions: [{ version_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', percentage: 100 }] },
  ];
  assert.deepEqual(selectActiveRollbackTarget(deployments, 'india-tourism-collector'), {
    workerName: 'india-tourism-collector',
    versionId: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
    deploymentId: 'latest-deployment',
  });
});

test('diagnostic baseline refuses split traffic, malformed IDs and invalid metadata', () => {
  assert.throws(() => selectActiveRollbackTarget([], 'india-tourism-collector'), /no Worker deployments/);
  assert.throws(() => selectActiveRollbackTarget([
    { id: 'split', created_on: '2026-11-27T12:00:00Z', versions: [
      { version_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', percentage: 50 },
      { version_id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc', percentage: 50 },
    ] },
  ], 'india-tourism-collector'), /one active Worker version at 100%/);
  assert.throws(() => selectActiveRollbackTarget([
    { id: 'bad-id', created_on: '2026-11-27T12:00:00Z', versions: [{ version_id: 'not-a-version-id', percentage: 100 }] },
  ], 'india-tourism-collector'), /version ID is invalid/);
  assert.throws(() => selectActiveRollbackTarget([
    { id: 'bad-date', created_on: 'unknown', versions: [{ version_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', percentage: 100 }] },
  ], 'india-tourism-collector'), /invalid deployment timestamps/);
});

test('diagnostic rollback verification requires the exact captured version', () => {
  const deployments = [
    { id: 'latest-deployment', created_on: '2026-11-27T12:00:00Z', versions: [{ version_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', percentage: 100 }] },
  ];
  assert.equal(verifyRollbackTarget(deployments, 'india-tourism-collector', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb').versionId,
    'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb');
  assert.throws(() => verifyRollbackTarget(deployments, 'india-tourism-collector', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'),
    /does not match the exact pre-diagnostic version/);
});

