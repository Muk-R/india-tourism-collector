import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { filterCities, getView, mockCities } from "../data.js";
import { normalizeCity } from "../api.js";

test("navigation resolves every primary section and city guide", () => {
  for (const route of ["home", "itineraries", "social", "saved"]) {
    assert.equal(getView(`#${route}`).type, route);
  }
  assert.equal(getView("#city/hyderabad").city.name, "Hyderabad");
  assert.equal(getView("#city/missing").type, "not-found");
  assert.equal(getView("#missing").type, "not-found");
});

test("city search is case insensitive, trimmed, and preserves all cities when blank", () => {
  assert.deepEqual(filterCities("  HYD ").map((city) => city.id), ["hyderabad"]);
  assert.deepEqual(filterCities("jaipur").map((city) => city.id), ["jaipur"]);
  assert.equal(filterCities("unknown").length, 0);
  assert.equal(filterCities("  ").length, mockCities.length);
});

test("live city routes and search use API records instead of the sample list", () => {
  const liveCities = [normalizeCity({ id: "c06387bf-0721-4c0f-9374-1cc641b4d106", name: "Hyderabad", state_name: "Telangana", radius_km: 40 })];
  assert.equal(getView(`#city/${liveCities[0].id}`, liveCities).city.name, "Hyderabad");
  assert.deepEqual(filterCities("hyderabad", liveCities).map((city) => city.id), [liveCities[0].id]);
  assert.equal(getView("#city/hyderabad", liveCities).type, "not-found");
});

test("mock records avoid unsupported ratings and dietary claims", () => {
  const text = JSON.stringify(mockCities);
  assert.match(text, /Mock city history summary/);
  assert.match(text, /details awaiting source review/);
  assert.match(text, /dietary details unknown/);
  assert.match(text, /ratings unknown/);
  assert.doesNotMatch(text, /star_rating|dietary_classification/);
});

test("document exposes accessible landmark navigation and mobile layout", async () => {
  const [html, css, app] = await Promise.all([
    readFile(new URL("../index.html", import.meta.url), "utf8"),
    readFile(new URL("../styles.css", import.meta.url), "utf8"),
    readFile(new URL("../app.js", import.meta.url), "utf8"),
  ]);
  assert.match(html, /href="#main-content"/);
  assert.match(html, /<main id="main-content"/);
  assert.match(html, /role="status"/);
  assert.match(html, /<nav class="bottom-nav" aria-label="Main navigation"/);
  assert.match(app, /id="city-grid" aria-live="polite"/);
  for (const label of ["Home", "Itineraries", "Social", "Saved"]) assert.match(html, new RegExp(`>${label}<\\/span>`));
  assert.match(css, /:focus-visible/);
  assert.match(css, /max-width: 480px/);
  assert.match(css, /prefers-reduced-motion/);
  assert.match(app, /aria-current/);
  assert.match(app, /role="status"/);
  assert.match(app, /role="alert"/);
  assert.match(app, /aria-busy/);
  assert.match(app, /data-use-samples/);
  assert.match(app, /approved city and place records/i);
  assert.match(app, /duration unknown/);
  assert.match(app, /No road times are guessed/);
  assert.match(html, /name="localise-api-base"/);
});
