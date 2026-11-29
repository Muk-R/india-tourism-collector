import { appendFileSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const VERSION_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function configuredWorkerName(configText) {
  return configText.match(/^name\s*=\s*"([a-z0-9_-]+)"/m)?.[1];
}

export function selectActiveRollbackTarget(deployments, expectedWorkerName) {
  if (!Array.isArray(deployments) || deployments.length === 0) {
    throw new Error('Wrangler returned no Worker deployments; refusing diagnostic rollout');
  }

  if (deployments.some((deployment) => !Number.isFinite(Date.parse(deployment?.created_on)))) {
    throw new Error('Wrangler returned invalid deployment timestamps; refusing diagnostic rollout');
  }

  const latest = deployments.reduce((newest, deployment) => (
    Date.parse(deployment.created_on) > Date.parse(newest.created_on) ? deployment : newest
  ));
  if (!Array.isArray(latest.versions) || latest.versions.length !== 1 || latest.versions[0].percentage !== 100) {
    throw new Error('Expected one active Worker version at 100%; refusing diagnostic rollout');
  }

  const versionId = latest.versions[0].version_id;
  if (!VERSION_ID.test(versionId || '')) throw new Error('Active Worker version ID is invalid');
  if (typeof latest.id !== 'string' || latest.id.length === 0) throw new Error('Active Worker deployment ID is invalid');

  return {
    workerName: expectedWorkerName,
    versionId,
    deploymentId: latest.id,
  };
}

export function verifyRollbackTarget(deployments, expectedWorkerName, expectedVersionId) {
  if (!VERSION_ID.test(expectedVersionId || '')) throw new Error('Expected rollback version ID is invalid');
  const active = selectActiveRollbackTarget(deployments, expectedWorkerName);
  if (active.versionId !== expectedVersionId) {
    throw new Error('Active Worker deployment does not match the exact pre-diagnostic version at 100%');
  }
  return active;
}

export function recordWorkerBaseline({ configText, deployments, expectedWorkerName, githubEnvPath, githubOutputPath }) {
  const workerName = configuredWorkerName(configText);
  if (!workerName || workerName !== expectedWorkerName) {
    throw new Error('Wrangler configuration does not identify the expected tourism Worker');
  }
  if (!githubEnvPath || !githubOutputPath) throw new Error('GitHub Actions output paths are unavailable');

  const target = selectActiveRollbackTarget(deployments, workerName);
  appendFileSync(githubEnvPath, `ROLLBACK_VERSION_ID=${target.versionId}\nBASELINE_DEPLOYMENT_ID=${target.deploymentId}\n`);
  appendFileSync(githubOutputPath, `rollback_version_id=${target.versionId}\nbaseline_deployment_id=${target.deploymentId}\n`);
  return target;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1])) {
  const [operation, deploymentJsonPath, configPath, expectedVersionId] = process.argv.slice(2);
  if (!['record', 'verify'].includes(operation) || !deploymentJsonPath || !configPath) {
    throw new Error('Expected operation (record or verify), deployment JSON, and Wrangler config paths');
  }

  const expectedWorkerName = 'india-tourism-collector';
  const configText = readFileSync(configPath, 'utf8');
  const deployments = JSON.parse(readFileSync(deploymentJsonPath, 'utf8'));
  if (operation === 'record') {
    const target = recordWorkerBaseline({
      configText,
      deployments,
      expectedWorkerName,
      githubEnvPath: process.env.GITHUB_ENV,
      githubOutputPath: process.env.GITHUB_OUTPUT,
    });
    console.log(`Captured exact active version for ${target.workerName}; 100% traffic baseline verified.`);
  } else {
    const workerName = configuredWorkerName(configText);
    if (!workerName || workerName !== expectedWorkerName) throw new Error('Wrangler configuration does not identify the expected tourism Worker');
    const target = verifyRollbackTarget(deployments, workerName, expectedVersionId);
    console.log(`Verified exact pre-diagnostic version for ${target.workerName} restored at 100% traffic.`);
  }
}
