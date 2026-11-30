import assert from "node:assert/strict";
import test from "node:test";
import { planItinerary } from "../src/index.ts";
import { adaptPublicCityPlaces } from "../src/public-places-adapter.ts";

const cityPlace = (id, extra = {}) => ({
  distance_km: 148.6,
  relevance_score: 93,
  place: {
    id,
    canonical_name: "Remote Fort",
    category: "historic_site",
    subcategory: "fort",
    latitude: 17.123,
    longitude: 78.456,
    description: "A sourced example description.",
    description_source: "wikidata",
    description_license: "CC BY-SA 4.0",
    wikipedia_url: "https://example.test/fort",
    image_url: "https://example.test/fort.jpg",
    image_author: "Example author",
    image_license: "CC BY-SA 4.0",
    importance_score: 91,
    quality_score: 63,
    review_status: "approved",
    sources: [{
      source_name: "wikidata",
      source_id: "Q123",
      source_url: "https://www.wikidata.org/wiki/Q123",
      attribution: "Wikidata contributors",
      license: "CC0",
      payload: { historic: "fort", fetched: true },
    }],
  },
  ...extra,
});

const withOsmHours = (id, opening_hours) => {
  const dto = cityPlace(id);
  dto.place.sources.push({
    source_name: "openstreetmap",
    source_id: "way/123",
    source_url: "https://www.openstreetmap.org/way/123",
    attribution: "© OpenStreetMap contributors",
    license: "ODbL-1.0",
    payload: { type: "way", id: 123, tags: { opening_hours } },
  });
  return dto;
};

const trip = (overrides = {}) => ({
  startDate: "2026-11-24",
  days: 1,
  utcOffset: "+05:30",
  hotelId: "hotel",
  selectedPlaceIds: ["fort"],
  ...overrides,
});

test("maps public CityPlace DTOs and preserves source metadata outside the scheduler model", () => {
  const dto = cityPlace("fort");
  const result = adaptPublicCityPlaces({ trip: trip(), cityPlaces: [dto] });

  assert.deepEqual(result.request.places, [{
    id: "fort",
    name: "Remote Fort",
    visitMinutes: null,
    openingHours: {},
    importance: 91,
  }]);
  assert.equal(result.request.places[0].distanceFromHotelKm, undefined);
  assert.deepEqual(result.sourceContext.cityPlaces, [dto]);
  assert.equal(result.sourceContext.cityPlaces[0].place.sources[0].source_id, "Q123");
});

test("unsupported visit facts remain unknown and selected public places need review", () => {
  const result = adaptPublicCityPlaces({ trip: trip(), cityPlaces: [cityPlace("fort")] });
  const planned = planItinerary(result.request);

  assert.equal(result.request.places[0].visitMinutes, null);
  assert.deepEqual(result.request.places[0].openingHours, {});
  assert.equal(planned.status, "needs_review");
  assert.match(planned.unscheduled[0].reason, /duration is unknown/);
});

test("only accepts a verified visit duration with a valid HTTPS provenance URL", () => {
  const verified = cityPlace("fort");
  Object.assign(verified.place, {
    visit_duration_minutes: 75,
    visit_duration_verified: true,
    visit_duration_source_url: "https://tourism.telangana.gov.in/fort-visit-info",
  });
  assert.equal(adaptPublicCityPlaces({ trip: trip(), cityPlaces: [verified] }).request.places[0].visitMinutes, 75);

  for (const invalid of [
    { visit_duration_minutes: 75, visit_duration_verified: false, visit_duration_source_url: "https://example.test" },
    { visit_duration_minutes: 75, visit_duration_verified: true, visit_duration_source_url: "http://example.test" },
    { visit_duration_minutes: 1441, visit_duration_verified: true, visit_duration_source_url: "https://example.test" },
    { visit_duration_minutes: 0, visit_duration_verified: true, visit_duration_source_url: "https://example.test" },
  ]) {
    const candidate = cityPlace("fort");
    Object.assign(candidate.place, invalid);
    assert.equal(adaptPublicCityPlaces({ trip: trip(), cityPlaces: [candidate] }).request.places[0].visitMinutes, null);
  }
});

test("retains remote attractions and sourced importance while leaving absent estimates unknown", () => {
  const remote = cityPlace("fort", { distance_km: 150, relevance_score: 100 });
  const result = adaptPublicCityPlaces({ trip: trip(), cityPlaces: [remote] });

  assert.equal(result.request.places.length, 1);
  assert.equal(result.request.places[0].importance, 91);
  assert.equal(result.sourceContext.cityPlaces[0].distance_km, 150);
  assert.equal(result.sourceContext.cityPlaces[0].place.latitude, 17.123);
  assert.equal(result.sourceContext.cityPlaces[0].place.longitude, 78.456);
  assert.equal(result.request.travelMinutes["hotel->fort"], null);
  assert.equal(result.request.travelMinutes["fort->hotel"], null);
});

test("preserves supplied directed travel estimates and fills missing legs with unknown", () => {
  const result = adaptPublicCityPlaces({
    trip: trip({ selectedPlaceIds: ["fort", "temple"] }),
    cityPlaces: [cityPlace("fort"), cityPlace("temple", { place: { ...cityPlace("temple").place, importance_score: null } })],
    travelMinutes: { "hotel->fort": 35, "fort->hotel": 42, "fort->temple": null },
  });

  assert.equal(result.request.travelMinutes["hotel->fort"], 35);
  assert.equal(result.request.travelMinutes["fort->hotel"], 42);
  assert.equal(result.request.travelMinutes["fort->temple"], null);
  assert.equal(result.request.travelMinutes["hotel->temple"], null);
  assert.equal(result.request.travelMinutes["temple->fort"], null);
  assert.equal(result.request.places.find((place) => place.id === "temple").importance, null);
});

test("parses weekly weekday and weekend rules from retained OSM payload tags", () => {
  const dto = withOsmHours("fort", "Mo-Fr 09:00-17:00; Sa-Su 10:00-14:00");
  const result = adaptPublicCityPlaces({ trip: trip(), cityPlaces: [dto] });

  assert.deepEqual(result.request.places[0].openingHours, {
    1: [{ open: "09:00", close: "17:00" }],
    2: [{ open: "09:00", close: "17:00" }],
    3: [{ open: "09:00", close: "17:00" }],
    4: [{ open: "09:00", close: "17:00" }],
    5: [{ open: "09:00", close: "17:00" }],
    6: [{ open: "10:00", close: "14:00" }],
    0: [{ open: "10:00", close: "14:00" }],
  });
  assert.equal(result.sourceContext.openingHoursEvidence[0].status, "parsed");
  assert.equal(result.sourceContext.openingHoursEvidence[0].sources[0].source_id, "way/123");
  assert.deepEqual(result.sourceContext.cityPlaces, [dto]);
});

test("parses multiple same-day intervals without merging the break", () => {
  const result = adaptPublicCityPlaces({
    trip: trip(), cityPlaces: [withOsmHours("fort", "Mo 09:00-12:00,13:00-17:00")],
  });
  assert.deepEqual(result.request.places[0].openingHours[1], [
    { open: "09:00", close: "12:00" },
    { open: "13:00", close: "17:00" },
  ]);
  assert.equal(result.request.places[0].openingHours[2], undefined);
});

test("explicit off and closed rules mark only the named weekdays closed", () => {
  const result = adaptPublicCityPlaces({
    trip: trip(), cityPlaces: [withOsmHours("fort", "Mo-Sa 09:00-17:00; Su off")],
  });
  assert.deepEqual(result.request.places[0].openingHours[0], []);
  assert.deepEqual(result.request.places[0].openingHours[1], [{ open: "09:00", close: "17:00" }]);
  const closedWord = adaptPublicCityPlaces({
    trip: trip(), cityPlaces: [withOsmHours("fort", "Su closed")],
  });
  assert.deepEqual(closedWord.request.places[0].openingHours[0], []);
  assert.equal(closedWord.request.places[0].openingHours[1], undefined);
});

test("absent opening-hours tags remain unknown and retain OSM source provenance", () => {
  const dto = cityPlace("fort");
  dto.place.sources.push({
    source_name: "openstreetmap", source_id: "way/123", attribution: "© OpenStreetMap contributors",
    license: "ODbL-1.0", payload: { type: "way", id: 123, tags: { tourism: "attraction" } },
  });
  const result = adaptPublicCityPlaces({ trip: trip(), cityPlaces: [dto] });

  assert.deepEqual(result.request.places[0].openingHours, {});
  assert.equal(result.sourceContext.openingHoursEvidence[0].status, "missing");
  assert.equal(result.sourceContext.openingHoursEvidence[0].sources[0].source_name, "openstreetmap");
  assert.equal(result.sourceContext.cityPlaces[0].place.sources[1].payload.tags.tourism, "attraction");
});

test("unsupported hours syntax remains unknown with raw value and attribution", () => {
  const raw = "Mo-Fr 09:00-17:00; PH off";
  const dto = withOsmHours("fort", raw);
  const result = adaptPublicCityPlaces({ trip: trip(), cityPlaces: [dto] });

  assert.deepEqual(result.request.places[0].openingHours, {});
  assert.equal(result.sourceContext.openingHoursEvidence[0].status, "unsupported");
  assert.equal(result.sourceContext.openingHoursEvidence[0].raw, raw);
  assert.match(result.sourceContext.openingHoursEvidence[0].reason, /unsupported/i);
  assert.equal(result.sourceContext.openingHoursEvidence[0].sources[0].attribution, "© OpenStreetMap contributors");
});

test("sunrise, overnight periods, comments, overlap, and malformed hours remain unknown", () => {
  for (const raw of ["Mo-Fr sunrise-sunset", "Mo 22:00-02:00", "Mo 09:00-17:00 (seasonal)", "Mo-Fr 09-17", "Mo-Fr 09:00-17:00; We 10:00-18:00"]) {
    const result = adaptPublicCityPlaces({ trip: trip(), cityPlaces: [withOsmHours("fort", raw)] });
    assert.deepEqual(result.request.places[0].openingHours, {}, raw);
    assert.equal(result.sourceContext.openingHoursEvidence[0].status, "unsupported", raw);
    assert.equal(result.sourceContext.openingHoursEvidence[0].raw, raw);
  }
});

test("conflicting OSM opening-hours values remain unknown with both sources retained", () => {
  const dto = withOsmHours("fort", "Mo-Fr 09:00-17:00");
  dto.place.sources.push({
    source_name: "openstreetmap", source_id: "way/124", attribution: "© OpenStreetMap contributors",
    license: "ODbL-1.0", payload: { type: "way", id: 124, tags: { opening_hours: "Mo-Fr 10:00-18:00" } },
  });
  const result = adaptPublicCityPlaces({ trip: trip(), cityPlaces: [dto] });

  assert.deepEqual(result.request.places[0].openingHours, {});
  assert.equal(result.sourceContext.openingHoursEvidence[0].status, "conflicting");
  assert.deepEqual(result.sourceContext.openingHoursEvidence[0].raw, ["Mo-Fr 09:00-17:00", "Mo-Fr 10:00-18:00"]);
  assert.equal(result.sourceContext.openingHoursEvidence[0].sources.length, 2);
});

test("derived OSM hours constrain scheduling and unsupported hours stay uncertain", () => {
  const dto = withOsmHours("fort", "Mo-Fr 09:00-10:00");
  const result = adaptPublicCityPlaces({
    trip: trip(), cityPlaces: [dto], travelMinutes: { "hotel->fort": 0, "fort->hotel": 0 },
  });
  // Visit duration is supplied independently here; the adapter never infers it.
  result.request.places[0].visitMinutes = 60;
  const planned = planItinerary(result.request);
  const visit = planned.days.flatMap((day) => day.activities).find((activity) => activity.kind === "visit");
  assert.equal(visit.starts_at.slice(11, 16), "09:00");

  const unsupported = adaptPublicCityPlaces({
    trip: trip(), cityPlaces: [withOsmHours("fort", "Mo-Fr sunrise-sunset")],
    travelMinutes: { "hotel->fort": 0, "fort->hotel": 0 },
  });
  unsupported.request.places[0].visitMinutes = 60;
  const uncertain = planItinerary(unsupported.request);
  assert.equal(uncertain.status, "partial");
  assert.equal(uncertain.days.flatMap((day) => day.activities).find((activity) => activity.kind === "visit").uncertainty, "unknown_hours");
});
