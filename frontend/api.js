const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const HTTPS = /^https:\/\//i;
const PAGE_SIZE = 100;
const MAX_PLACE_PAGES = 50;

export function normalizeCity(row, index = 0) {
  if (!row || typeof row.id !== "string" || !UUID.test(row.id) || typeof row.name !== "string" || !row.name.trim()) return null;
  return {
    id: row.id,
    name: row.name.trim(),
    state: typeof row.state_name === "string" ? row.state_name.trim() : "",
    countryCode: typeof row.country_code === "string" ? row.country_code : "IN",
    latitude: finiteCoordinate(row.latitude, -90, 90),
    longitude: finiteCoordinate(row.longitude, -180, 180),
    radiusKm: Number.isInteger(row.radius_km) ? row.radius_km : null,
    color: ["saffron", "rose", "blue", "sage"][index % 4],
    isMock: false,
  };
}

export function resolveItineraryCity(cities, selectedCityId = "") {
  return cities.find((city) => city.id === selectedCityId)
    || cities.find((city) => city.name.toLocaleLowerCase() === "hyderabad")
    || cities[0]
    || null;
}

export function resolveScopedPlaces(places, radiusKm, scope = "city") {
  if (!Array.isArray(places) || !Number.isFinite(radiusKm) || radiusKm <= 0) return [];
  return places.filter((place) => Number.isFinite(place.distanceKm) && place.distanceKm >= 0 && place.distanceKm <= 150
    && (scope === "nearby_escapes" ? place.distanceKm > radiusKm : place.distanceKm <= radiusKm));
}

function finiteCoordinate(value, min, max) {
  return typeof value === "number" && Number.isFinite(value) && value >= min && value <= max ? value : null;
}

function sourceLinks(sources) {
  if (!Array.isArray(sources)) return [];
  return sources.filter((source) => source && typeof source.source_url === "string" && HTTPS.test(source.source_url));
}

function evidenceUrl(source, sources) {
  if (typeof source === "string" && HTTPS.test(source)) return source;
  if (typeof source !== "string") return "";
  const match = sources.find((item) => item.source_name?.toLowerCase() === source.toLowerCase());
  return match?.source_url || "";
}

function sourcedText(value, source, license, sources) {
  return typeof value === "string" && value.trim() && evidenceUrl(source, sources)
    && typeof license === "string" && license.trim() ? value.trim() : "";
}

export function normalizePublicPlace(row) {
  const place = row?.place;
  if (!place || typeof place.id !== "string" || !UUID.test(place.id) || typeof place.canonical_name !== "string") return null;
  const sources = sourceLinks(place.sources);
  const visiting = place.visiting_info && typeof place.visiting_info === "object" && !Array.isArray(place.visiting_info)
    ? place.visiting_info : {};
  const visitingSource = typeof visiting.source_url === "string" && HTTPS.test(visiting.source_url) ? visiting.source_url : "";
  const visitingVerified = visiting.verified === true && Boolean(visitingSource);
  const imageSource = typeof place.image_source_url === "string" && HTTPS.test(place.image_source_url) ? place.image_source_url : "";
  const image = typeof place.image_url === "string" && HTTPS.test(place.image_url)
    && imageSource && typeof place.image_author === "string" && place.image_author.trim()
    && typeof place.image_license === "string" && place.image_license.trim()
    ? { url: place.image_url, sourceUrl: imageSource, author: place.image_author.trim(), license: place.image_license.trim() }
    : null;
  const history = Array.isArray(place.historical_points)
    ? place.historical_points.map((point) => ({
      text: typeof point?.text === "string" && point.text.trim() && typeof point?.source_url === "string" && HTTPS.test(point.source_url) ? point.text.trim() : "",
      sourceUrl: typeof point?.source_url === "string" && HTTPS.test(point.source_url) ? point.source_url : "",
    })).filter((point) => point.text && point.sourceUrl)
    : [];
  const descriptionSource = evidenceUrl(place.description_source, sources);

  return {
    id: place.id,
    name: place.canonical_name.trim(),
    category: typeof place.category === "string" ? place.category : "",
    subcategory: typeof place.subcategory === "string" ? place.subcategory : "",
    address: typeof place.address === "string" ? place.address.trim() : "",
    description: sourcedText(place.description, place.description_source, place.description_license, sources),
    descriptionSource,
    website: typeof place.website_url === "string" && HTTPS.test(place.website_url) ? place.website_url : "",
    phone: typeof place.phone === "string" && place.phone.trim() && sources.length ? place.phone.trim() : "",
    image,
    history,
    visiting: visitingVerified ? {
      sourceUrl: visitingSource,
      opening: typeof visiting.opening_text === "string" ? visiting.opening_text : "",
      closing: typeof visiting.closing_text === "string" ? visiting.closing_text : "",
      weeklyClosed: typeof visiting.weekly_closed_text === "string" ? visiting.weekly_closed_text : "",
      fee: visiting.fees_verified === true && typeof visiting.entry_fee === "string" ? visiting.entry_fee : "",
    } : null,
    visitDurationMinutes: place.visit_duration_verified === true
      && Number.isInteger(place.visit_duration_minutes) && place.visit_duration_minutes > 0
      && typeof place.visit_duration_source_url === "string" && HTTPS.test(place.visit_duration_source_url)
      ? place.visit_duration_minutes : null,
    visitDurationSource: place.visit_duration_verified === true && typeof place.visit_duration_source_url === "string" && HTTPS.test(place.visit_duration_source_url)
      ? place.visit_duration_source_url : "",
    latitude: finiteCoordinate(place.latitude, -90, 90),
    longitude: finiteCoordinate(place.longitude, -180, 180),
    importance: Number.isFinite(place.importance_score) ? place.importance_score : null,
    sources,
    distanceKm: Number.isFinite(row.distance_km) ? row.distance_km : null,
    isMock: false,
  };
}

export function createLocaliseApi({ baseUrl = "", fetchImpl = globalThis.fetch, pageSize = PAGE_SIZE, maxPlacePages = MAX_PLACE_PAGES } = {}) {
  const base = String(baseUrl).trim().replace(/\/+$/, "");
  if (typeof fetchImpl !== "function") throw new TypeError("A fetch implementation is required.");

  async function getJson(path) {
    const response = await fetchImpl(`${base}${path}`, { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`Localise API request failed (${response.status}).`);
    return response.json();
  }

  return {
    async cities() {
      const rows = await getJson("/public/cities");
      if (!Array.isArray(rows)) throw new Error("The city endpoint returned an invalid response.");
      return rows.map((row, index) => normalizeCity(row, index)).filter(Boolean);
    },
    async cityPlaces(cityId) {
      if (typeof cityId !== "string" || !UUID.test(cityId)) throw new Error("A valid city ID is required.");
      const found = new Map();
      let incomplete = false;
      for (let page = 0; page < maxPlacePages; page += 1) {
        const offset = page * pageSize;
        const rows = await getJson(`/public/places?city_id=${encodeURIComponent(cityId)}&limit=${pageSize}&offset=${offset}`);
        if (!Array.isArray(rows)) throw new Error("The places endpoint returned an invalid response.");
        let added = 0;
        for (const row of rows) {
          const place = normalizePublicPlace(row);
          if (place && !found.has(place.id)) {
            found.set(place.id, place);
            added += 1;
          }
        }
        if (rows.length < pageSize) break;
        if (added === 0) {
          incomplete = true;
          break;
        }
        if (page === maxPlacePages - 1) incomplete = true;
      }
      return { places: [...found.values()], incomplete };
    },
    async planItinerary(input) {
      const response = await fetchImpl(`${base}/public/itineraries/plan`, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(input),
      });
      if (!response.ok) throw new Error(`Itinerary planning is unavailable (${response.status}).`);
      return response.json();
    },
  };
}

export function groupPlacesByCategory(places) {
  const groups = { attraction: [], food: [], accommodation: [], other: [] };
  for (const place of places) {
    if (place.category === "attraction") groups.attraction.push(place);
    else if (place.category === "food") groups.food.push(place);
    else if (place.category === "accommodation") groups.accommodation.push(place);
    else groups.other.push(place);
  }
  return groups;
}

export function buildItineraryPlanInput({ cityId, startDate, days, selectedPlaceIds, durationHours, startTime, tripScope = "city" }) {
  const input = {
    city_id: cityId,
    start_date: startDate,
    days,
    utc_offset: "+05:30",
    selected_place_ids: selectedPlaceIds,
    trip_scope: tripScope,
  };
  if (durationHours !== null && durationHours !== undefined) {
    input.duration_hours = durationHours;
    input.start_time = startTime;
  }
  return input;
}
