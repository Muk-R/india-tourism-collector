import assert from "node:assert/strict";
import { chromium } from "playwright";

const baseUrl = process.env.PILOT_WORKER_URL || "http://127.0.0.1:8787";
const executablePath = process.env.GSTACK_CHROMIUM_PATH || undefined;
const args = process.env.GSTACK_CHROMIUM_NO_SANDBOX === "1" ? ["--no-sandbox"] : [];
const browser = await chromium.launch({ headless: true, executablePath, args });

try {
  const page = await browser.newPage();
  const response = await page.goto(`${baseUrl}/health`, { waitUntil: "domcontentloaded" });
  assert.equal(response?.status(), 200, "health endpoint must return HTTP 200 in Chromium");
  const payload = await response.json();
  assert.deepEqual(payload, { ok: true, service: "india-tourism-collector" });
  console.log(JSON.stringify({ browser: "chromium", status: response.status(), payload }));
} finally {
  await browser.close();
}
