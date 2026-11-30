import test from "node:test";
import assert from "node:assert/strict";
import { buildItineraryPlanInput, createLocaliseApi, normalizeCity, normalizePublicPlace, resolveItineraryCity, resolveScopedPlaces } from "../api.js";

const cityId = "c06387bf-0721-4c0f-9374-1cc641b4d106";
const placeId = "7023d5b9-31ec-4934-8715-99423a734512";

test("normalizes only valid city records and preserves the configured city scope", () => {
  assert.deepEqual(normalizeCity({ id: cityId, name: "Hyderabad", state_name: "Telangana", latitude: 17.385, longitude: 78.4867, radius_km: 40 }), {
    id: cityId, name: "Hyderabad", state: "Telangana", countryCode: "IN", latitude: 17.385,
    longitude: 78.4867, radiusKm: 40, color: "saffron", isMock: false,
  });
  assert.equal(normalizeCity({ id: "not-a-uuid", name: "Fake" }), null);
});

test("Smart Trips defaults to Hyderabad and honors an explicit city selection", () => {
  const delhi = { id: "delhi", name: "Delhi" };
  const hyderabad = { id: "hyd", name: "Hyderabad" };
  assert.equal(resolveItineraryCity([delhi, hyderabad]).id, "hyd");
  assert.equal(resolveItineraryCity([delhi, hyderabad], "delhi").id, "delhi");
  assert.equal(resolveItineraryCity([]), null);
});

test("Smart Trips separates core-city places from nearby escapes by configured radius", () => {
  const places = [{ id: "core", distanceKm: 40 }, { id: "escape", distanceKm: 40.1 }, { id: "too-far", distanceKm: 150.1 }, { id: "unknown", distanceKm: null }];
  assert.deepEqual(resolveScopedPlaces(places, 40).map((place) => place.id), ["core"]);
  assert.deepEqual(resolveScopedPlaces(places, 40, "nearby_escapes").map((place) => place.id), ["escape"]);
});

test("hides fields without the evidence needed to show them", () => {
  const place = normalizePublicPlace({ distance_km: 2, place: {
    id: placeId, canonical_name: "A place", category: "attraction",
    description: "Unsourced description", description_source: "wikipedia", description_license: "CC BY-SA",
    phone: "+91 12345", website_url: "javascript:alert(1)", image_url: "https://example.test/p.jpg",
    image_source_url: "https://example.test/page", image_author: "Author", image_license: "CC BY 4.0",
    visiting_info: { verified: false, opening_text: "Daily" },
    visit_duration_minutes: 60, visit_duration_verified: false, visit_duration_source_url: "https://example.test/duration",
    historical_points: [{ text: "Uncited history" }], sources: [{ source_name: "openstreetmap", source_url: "https://openstreetmap.org/" }],
  } });
  assert.equal(place.description, "");
  assert.equal(place.website, "");
  assert.equal(place.visiting, null);
  assert.equal(place.visitDurationMinutes, null);
  assert.equal(place.history.length, 0);
  assert.equal(place.image.license, "CC BY 4.0");
  assert.equal(place.phone, "+91 12345");
});

test("exposes a description only when a linked source and license are present", () => {
  const place = normalizePublicPlace({ place: {
    id: placeId, canonical_name: "A place", description: "Sourced text", description_source: "wikipedia",
    description_license: "CC BY-SA", sources: [{ source_name: "wikipedia", source_url: "https://en.wikipedia.org/wiki/Example" }],
  } });
  assert.equal(place.description, "Sourced text");
  assert.equal(place.descriptionSource, "https://en.wikipedia.org/wiki/Example");
});

test("fetches place pages with offset and stops when the API repeats a page", async () => {
  const urls = [];
  const first = Array.from({ length: 2 }, (_, index) => ({
    distance_km: index + 1,
    place: { id: `7023d5b9-31ec-4934-8715-99423a73450${index}`, canonical_name: `Place ${index}`, category: "attraction" },
  }));
  const api = createLocaliseApi({
    baseUrl: "https://api.example.test/",
    pageSize: 2,
    fetchImpl: async (url) => {
      urls.push(url);
      return { ok: true, json: async () => first };
    },
  });
  const result = await api.cityPlaces(cityId);
  assert.equal(result.places.length, 2);
  assert.equal(result.incomplete, true);
  assert.match(urls[0], /offset=0/);
  assert.match(urls[1], /offset=2/);
});

test("passes itinerary duration and start time through to the API", async () => {
  let sent;
  const api = createLocaliseApi({
    fetchImpl: async (_url, options) => {
      sent = JSON.parse(options.body);
      return { ok: true, json: async () => ({ status: "partial", days: [], unscheduled: [] }) };
    },
  });
  await api.planItinerary({ city_id: cityId, days: 1, duration_hours: 4, start_time: "09:00" });
  assert.equal(sent.duration_hours, 4);
  assert.equal(sent.start_time, "09:00");
});

test("omits start_time when the itinerary has no explicit duration", () => {
  const input = buildItineraryPlanInput({
    cityId,
    startDate: "2026-12-01",
    days: 2,
    selectedPlaceIds: [placeId],
  });
  assert.equal(input.utc_offset, "+05:30");
  assert.equal(input.trip_scope, "city");
  assert.equal("start_time" in input, false);
  assert.equal("duration_hours" in input, false);
});
