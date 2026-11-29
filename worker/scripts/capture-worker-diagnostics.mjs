import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const ALLOWED_STAGES = new Set([
  'bindings',
  'url_validation',
  'credential_format',
  'fetch_start',
  'fetch_exception',
  'upstream_response',
  'response_parse_failure',
  'configuration_failure',
  'request_failure',
]);
const TERMINAL_STAGES = new Set(['upstream_response', 'request_failure']);
const SAFE_KINDS = new Set(['postgrest_http', 'fetch_or_configuration', 'invalid_upstream_json', 'database_request']);
const SAFE_CATEGORIES = new Set([
  'success', 'http_error', 'timeout', 'dns', 'connection', 'tls', 'fetch_type_error',
  'network_exception', 'unknown_exception', 'invalid_url', 'invalid_expected_project_ref',
  'project_mismatch', 'required_binding_missing', 'invalid_json',
]);

function parseMessage(message) {
  const parts = Array.isArray(message) ? message : [message];
  const marker = parts.findIndex((part) => part === 'tourism_db_stage');
  if (marker < 0 || marker + 1 >= parts.length) return null;

  const payload = parts[marker + 1];
  if (payload && typeof payload === 'object' && !Array.isArray(payload)) return payload;
  if (typeof payload !== 'string') return null;
  try {
    const parsed = JSON.parse(payload);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

export function parseWranglerDiagnosticEvents(text, requestId) {
  if (typeof requestId !== 'string' || !/^[a-f0-9]{16}-[A-Z]{3}$/i.test(requestId)) return [];
  const result = [];
  for (const line of String(text).split(/\r?\n/)) {
    let envelope;
    try { envelope = JSON.parse(line); } catch { continue; }
    if (!envelope || typeof envelope !== 'object' || !Array.isArray(envelope.logs)) continue;
    for (const log of envelope.logs) {
      const item = parseMessage(log?.message);
      if (!item || item.request_id !== requestId || !ALLOWED_STAGES.has(item.stage)) continue;
      const row = {
        request_id: requestId,
        operation: ['public_cities', 'public_places'].includes(item.operation) ? item.operation : null,
        stage: item.stage,
      };
      for (const key of [
        'supabase_url_present', 'supabase_secret_key_present', 'valid', 'project_match',
        'expected_project_ref_configured', 'format_valid',
      ]) {
        if (typeof item[key] === 'boolean') row[key] = item[key];
      }
      if (item.stage === 'credential_format' && ['sb_secret', 'legacy_jwt', 'other', 'missing'].includes(item.kind)) {
        row.kind = item.kind;
      }
      if (item.stage === 'fetch_start' && ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].includes(item.method)) {
        row.method = item.method;
      }
      if (item.stage === 'fetch_start' && item.upstream === 'supabase_rest') row.upstream = item.upstream;
      if (SAFE_CATEGORIES.has(item.category)) row.category = item.category;
      if (SAFE_KINDS.has(item.kind)) row.kind = item.kind;
      if (Number.isInteger(item.status) && item.status >= 100 && item.status <= 599) row.status = item.status;
      if (typeof item.code === 'string' && /^[A-Z0-9]{4,16}$/.test(item.code)) row.code = item.code;
      result.push(row);
    }
  }
  return result;
}

function usage() {
  throw new Error('Usage: capture-worker-diagnostics.mjs <wait|print> <wrangler-jsonl-path> <ray-id> [timeout-seconds]');
}

async function main() {
  const [mode, logPath, requestId, timeoutValue = '45'] = process.argv.slice(2);
  if (!['wait', 'print'].includes(mode) || !logPath || !requestId) usage();
  const timeoutSeconds = Number(timeoutValue);
  if (mode === 'wait' && (!Number.isInteger(timeoutSeconds) || timeoutSeconds < 1 || timeoutSeconds > 120)) usage();

  const readSafeEvents = () => {
    let content = '';
    try { content = readFileSync(logPath, 'utf8'); } catch { return []; }
    return parseWranglerDiagnosticEvents(content, requestId);
  };

  if (mode === 'wait') {
    const deadline = Date.now() + timeoutSeconds * 1000;
    while (Date.now() < deadline) {
      if (readSafeEvents().some((event) => TERMINAL_STAGES.has(event.stage))) {
        console.log(`Structured terminal diagnostic captured for request ${requestId}.`);
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    throw new Error(`No structured terminal diagnostic matching request ${requestId} arrived within ${timeoutSeconds} seconds`);
  }

  const events = readSafeEvents();
  if (events.length === 0) {
    console.log('No structured database diagnostic stage events were captured for the request.');
    return;
  }
  for (const event of events) console.log(JSON.stringify(event));
}

if (process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1])) await main();
