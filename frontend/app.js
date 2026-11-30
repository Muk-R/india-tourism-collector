import { buildItineraryPlanInput, createLocaliseApi, groupPlacesByCategory, resolveItineraryCity, resolveScopedPlaces } from "./api.js";
import { filterCities, getView, mockCities, mockItinerary } from "./data.js";

const main = document.querySelector("#main-content");
const navLinks = [...document.querySelectorAll("[data-nav]")];
const apiBase = document.querySelector('meta[name="localise-api-base"]')?.content?.trim() || "";
const api = createLocaliseApi({ baseUrl: apiBase });
const saved = new Set();
let cities = [];
let mode = "loading";
let query = "";
let apiError = "";
let tripError = "";
let tripResult = null;
let itineraryCityId = "";
let itineraryScope = "city";
const placeCache = new Map();
const placeLoadErrors = new Map();
const placeLoads = new Set();

const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
const isMock = () => mode === "mock";
const classForCategory = (value) => String(value || "Place").replace(/[_-]+/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
const cityIntro = (city) => city.isMock ? city.intro : [city.state, city.countryCode === "IN" ? "India" : city.countryCode].filter(Boolean).join(" · ");

function cityCard(city, index) {
  const mock = city.isMock !== false;
  const tag = mock ? '<span class="mock-tag">MOCK GUIDE</span>' : '<span class="live-tag">LIVE CITY</span>';
  const summary = mock ? city.intro : cityIntro(city);
  return `<a class="city-card card-${index}" href="#city/${encodeURIComponent(city.id)}" aria-label="Explore ${escapeHtml(city.name)}, ${mock ? "sample guide" : "city data"}">
    <div class="city-art ${escapeHtml(city.color || "saffron")}" aria-hidden="true"><span class="art-orbit orbit-one"></span><span class="art-orbit orbit-two"></span><span class="art-letter">${escapeHtml(city.name.slice(0, 1))}</span><span class="art-caption">FIELD NOTES&nbsp; / &nbsp;${String(index + 1).padStart(2, "0")}</span></div>
    <div class="city-card-copy"><div class="eyebrow">${escapeHtml(city.region || cityIntro(city))} ${tag}</div><h3>${escapeHtml(city.name)}</h3>${summary ? `<p>${escapeHtml(summary)}</p>` : ""}${!mock && city.radiusKm ? `<span class="source-note">Collection radius: ${city.radiusKm} km</span>` : ""}<span class="text-link">Open city guide <span aria-hidden="true">→</span></span></div>
  </a>`;
}

function cityGridMarkup() {
  const matches = filterCities(query, cities);
  return matches.length ? matches.map(cityCard).join("") : `<div class="empty-state" role="status"><span class="empty-glyph" aria-hidden="true">⌕</span><h3>${cities.length ? "No cities found" : "No enabled cities are available"}</h3><p>${cities.length ? "Try another spelling or clear the search." : "The live city endpoint returned no enabled cities."}</p>${cities.length ? '<button class="quiet-button" data-clear-search>Clear search</button>' : ""}</div>`;
}

function homeView() {
  const mock = isMock();
  const description = mock
    ? "Preview edition · sample content, not verified travel data"
    : "Approved city and place records · unavailable facts are left blank";
  return `<div class="page-wrap">
    <section class="home-hero" aria-labelledby="page-title"><div class="hero-copy"><p class="eyebrow"><span class="sun-mark" aria-hidden="true">✳</span> A MORE HUMAN WAY TO EXPLORE</p><h1 id="page-title">Find your way<br /><em>into a place.</em></h1><p class="hero-intro">Thoughtful city guides, gentle plans, and the little details that make a trip yours.</p><label class="search-box"><span aria-hidden="true">⌕</span><span class="sr-only">Search city guides</span><input id="city-search" type="search" placeholder="Try a city name" value="${escapeHtml(query)}" autocomplete="off" /><kbd>⌘ K</kbd></label><p class="data-note"><span aria-hidden="true">◌</span> ${escapeHtml(description)}</p></div><div class="hero-art" aria-hidden="true"><div class="sun-disc"></div><div class="arch arch-back"></div><div class="arch arch-front"><span></span></div><div class="hero-art-label">A PLACE<br />TAKES SHAPE</div><div class="hero-side-note">01 — 02<br />CITY NOTES</div></div></section>
    <section class="section-block city-section" aria-labelledby="cities-title"><div class="section-heading"><div><p class="eyebrow">START SOMEWHERE</p><h2 id="cities-title">A city, at a glance<span class="period">.</span></h2></div><span class="count-label">${cities.length} ${mock ? "SAMPLE CITIES" : "CITIES"}</span></div><div class="city-grid" id="city-grid" aria-live="polite">${cityGridMarkup()}</div></section>
    ${mock ? '<section class="quiet-banner"><span class="banner-mark" aria-hidden="true">✳</span><div><p class="eyebrow">MADE FOR THE WAY YOU TRAVEL</p><p>Good trips leave space for a little surprise.</p></div><span class="banner-arrow" aria-hidden="true">→</span></section>' : ""}
    <footer class="site-footer"><span>LOCALISE <span class="footer-dot">·</span> A PERSONAL CITY GUIDE</span><span>${mock ? "Preview edition" : "Live city records"} <span aria-hidden="true">✳</span></span></footer>
  </div>`;
}

function loadingPanel(label) {
  return `<div class="empty-panel" role="status"><span class="loading-mark" aria-hidden="true">✳</span><h2>${escapeHtml(label)}</h2><p>Please wait while the city records load.</p></div>`;
}

function sourceLinksMarkup(sources) {
  if (!sources?.length) return "";
  const unique = [...new Map(sources.map((source) => [source.source_url, source])).values()];
  return `<div class="place-sources"><span class="eyebrow">SOURCES</span>${unique.map((source) => `<a href="${escapeHtml(source.source_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(source.source_name || "View source")}</a>`).join("")}</div>`;
}

function realPlaceCard(place) {
  const savedState = saved.has(place.id);
  const details = [place.description, place.address].filter(Boolean);
  const contact = [place.phone, place.website].filter(Boolean);
  const visit = place.visiting;
  return `<article class="place-card live-place-card">
    ${place.image ? `<a class="place-photo" href="${escapeHtml(place.image.sourceUrl)}" target="_blank" rel="noopener noreferrer"><img loading="lazy" src="${escapeHtml(place.image.url)}" alt="${escapeHtml(place.name)}" /><span>Photo: ${escapeHtml(place.image.author)} · ${escapeHtml(place.image.license)}</span></a>` : ""}
    <div class="place-glyph" aria-hidden="true">${place.category === "food" ? "◒" : place.category === "accommodation" ? "⌂" : "✳"}</div><div class="place-copy"><p class="eyebrow">${escapeHtml(classForCategory(place.subcategory || place.category))}</p><h3>${escapeHtml(place.name)}</h3>
      ${details.map((detail) => `<p>${escapeHtml(detail)}</p>`).join("")}
      ${place.visitDurationMinutes ? `<p class="verified-fact">Visit duration: ${place.visitDurationMinutes} min <a href="${escapeHtml(place.visitDurationSource)}" target="_blank" rel="noopener noreferrer">Source</a></p>` : ""}
      ${visit ? `<div class="verified-fact">${visit.opening ? `<p>Hours: ${escapeHtml(visit.opening)}${visit.closing ? ` – ${escapeHtml(visit.closing)}` : ""}</p>` : ""}${visit.weeklyClosed ? `<p>Weekly closure: ${escapeHtml(visit.weeklyClosed)}</p>` : ""}${visit.fee ? `<p>Entry fee: ${escapeHtml(visit.fee)}</p>` : ""}<a href="${escapeHtml(visit.sourceUrl)}" target="_blank" rel="noopener noreferrer">Visiting information source</a></div>` : ""}
      ${contact.map((item) => item.startsWith("https://") ? `<p><a href="${escapeHtml(item)}" target="_blank" rel="noopener noreferrer">Official website</a></p>` : `<p><a href="tel:${escapeHtml(item.replace(/[^+\d]/g, ""))}">${escapeHtml(item)}</a></p>`).join("")}
      ${place.history.length ? `<div class="history-points">${place.history.map((point) => `<p>${escapeHtml(point.text)} <a href="${escapeHtml(point.sourceUrl)}" target="_blank" rel="noopener noreferrer">History source</a></p>`).join("")}</div>` : ""}
      ${sourceLinksMarkup(place.sources)}
    </div><button class="save-button ${savedState ? "is-saved" : ""}" data-save="${escapeHtml(place.id)}" aria-label="${savedState ? "Remove" : "Save"} ${escapeHtml(place.name)}" aria-pressed="${savedState}">${savedState ? "♥" : "♡"}</button>
  </article>`;
}

function miniPlace(place) {
  return `<article class="mini-card"><span class="mini-icon" aria-hidden="true">${place.category === "food" ? "◒" : "⌂"}</span><div><h3>${escapeHtml(place.name)}</h3>${place.description ? `<p>${escapeHtml(place.description)}</p>` : ""}${place.address ? `<p>${escapeHtml(place.address)}</p>` : ""}${place.website ? `<a href="${escapeHtml(place.website)}" target="_blank" rel="noopener noreferrer">Official website</a>` : ""}${sourceLinksMarkup(place.sources)}</div></article>`;
}

function cityView(city) {
  if (city.isMock !== false) {
    const savedPlaces = city.attractions.map((place) => `<article class="place-card"><div class="place-glyph" aria-hidden="true">${place.icon}</div><div class="place-copy"><p class="eyebrow">${escapeHtml(place.category)}</p><h3>${escapeHtml(place.name)}</h3><p>${escapeHtml(place.note)}</p></div><button class="save-button ${saved.has(place.id) ? "is-saved" : ""}" data-save="${escapeHtml(place.id)}" aria-label="${saved.has(place.id) ? "Remove" : "Save"} ${escapeHtml(place.name)}" aria-pressed="${saved.has(place.id)}">${saved.has(place.id) ? "♥" : "♡"}</button></article>`).join("");
    return `<div class="page-wrap city-page"><a class="back-link" href="#home">← All cities</a><section class="city-header ${escapeHtml(city.color)}"><div class="city-header-copy"><p class="eyebrow">${escapeHtml(city.region)} <span class="mock-tag">MOCK GUIDE</span></p><h1>${escapeHtml(city.name)}<span class="period">.</span></h1><p>${escapeHtml(city.intro)}</p></div><div class="city-header-art" aria-hidden="true"><span>${escapeHtml(city.name.slice(0, 1))}</span><small>LOCALISE<br />FIELD NOTES</small></div></section><div class="city-content"><section class="history-panel"><div><p class="eyebrow">A SENSE OF PLACE <span class="mock-tag">MOCK COPY</span></p><h2>The story so far</h2><p>${escapeHtml(city.history)}</p><span class="source-note">Sources and attribution will appear when this guide is verified.</span></div></section><section class="section-block"><div class="section-heading"><h2>Landmarks & places<span class="period">.</span></h2><span class="count-label">${city.attractions.length} SAMPLE PLACES</span></div><div class="place-list">${savedPlaces}</div></section><div class="city-columns"><section class="mini-section"><p class="eyebrow">TASTE THE CITY</p><h2>Food & drink</h2>${city.restaurants.map((item) => `<article class="mini-card"><span class="mini-icon" aria-hidden="true">◒</span><div><h3>${escapeHtml(item.name)}</h3><p>${escapeHtml(item.note)}</p></div></article>`).join("")}</section><section class="mini-section"><p class="eyebrow">A PLACE TO LAND</p><h2>Places to stay</h2>${city.stays.map((item) => `<article class="mini-card"><span class="mini-icon" aria-hidden="true">⌂</span><div><h3>${escapeHtml(item.name)}</h3><p>${escapeHtml(item.note)}</p></div></article>`).join("")}</section></div></div></div>`;
  }

  const payload = placeCache.get(city.id);
  if (!payload) return `<div class="page-wrap city-page"><a class="back-link" href="#home">← All cities</a><section class="city-header ${escapeHtml(city.color)}"><div class="city-header-copy"><p class="eyebrow">${escapeHtml(cityIntro(city))} <span class="live-tag">LIVE CITY</span></p><h1>${escapeHtml(city.name)}<span class="period">.</span></h1>${city.radiusKm ? `<p>Approved places within the ${city.radiusKm} km collection radius.</p>` : ""}</div><div class="city-header-art" aria-hidden="true"><span>${escapeHtml(city.name.slice(0, 1))}</span><small>LOCALISE<br />CITY GUIDE</small></div></section>${placeLoadErrors.has(city.id) ? `<section class="empty-panel" role="alert"><h2>Place records could not be loaded</h2><p>Try again. Missing details will remain hidden.</p><button class="primary-link" data-retry-city="${escapeHtml(city.id)}">Retry place data</button></section>` : loadingPanel(`Loading approved places for ${city.name}…`)}</div>`;

  const groups = groupPlacesByCategory(payload.places);
  const history = payload.places.flatMap((place) => place.history.map((item) => ({ ...item, placeName: place.name })));
  const historySection = history.length ? `<section class="history-panel" aria-labelledby="history-title"><div><p class="eyebrow">SOURCED HISTORICAL NOTES</p><h2 id="history-title">A sense of place</h2>${history.map((item) => `<p>${escapeHtml(item.text)} <span class="source-note">${escapeHtml(item.placeName)} · <a href="${escapeHtml(item.sourceUrl)}" target="_blank" rel="noopener noreferrer">Source</a></span></p>`).join("")}</div></section>` : "";
  const incompleteNote = payload.incomplete ? '<p class="data-note" role="status">The API pagination limit prevented loading every place. Showing the unique records returned so far.</p>' : "";
  const food = groups.food.length ? `<section class="mini-section" aria-labelledby="food-title"><p class="eyebrow">TASTE THE CITY</p><h2 id="food-title">Food & drink</h2>${groups.food.map(miniPlace).join("")}</section>` : "";
  const stays = groups.accommodation.length ? `<section class="mini-section" aria-labelledby="stay-title"><p class="eyebrow">A PLACE TO LAND</p><h2 id="stay-title">Places to stay</h2>${groups.accommodation.map(miniPlace).join("")}</section>` : "";
  return `<div class="page-wrap city-page"><a class="back-link" href="#home">← All cities</a><section class="city-header ${escapeHtml(city.color)}"><div class="city-header-copy"><p class="eyebrow">${escapeHtml(cityIntro(city))} <span class="live-tag">APPROVED PLACE DATA</span></p><h1>${escapeHtml(city.name)}<span class="period">.</span></h1>${city.radiusKm ? `<p>Approved places within the ${city.radiusKm} km collection radius.</p>` : ""}</div><div class="city-header-art" aria-hidden="true"><span>${escapeHtml(city.name.slice(0, 1))}</span><small>LOCALISE<br />CITY GUIDE</small></div></section><div class="city-content">${historySection}${incompleteNote}<section class="section-block" aria-labelledby="places-title"><div class="section-heading"><div><p class="eyebrow">WORTH A CLOSER LOOK</p><h2 id="places-title">Landmarks & places<span class="period">.</span></h2></div><span class="count-label">${payload.places.length} APPROVED RECORDS</span></div>${groups.attraction.length ? `<div class="place-list">${groups.attraction.map(realPlaceCard).join("")}</div>` : '<div class="empty-state" role="status"><h3>No approved attractions are available</h3></div>'}</section>${food || stays ? `<div class="city-columns">${food}${stays}</div>` : ""}</div></div>`;
}

function sampleItineraryView() {
  return `<div class="page-wrap simple-page"><p class="eyebrow">YOUR DAYS, OPEN</p><h1>Make room<br /><em>for the good bits.</em></h1><p class="hero-intro">A flexible plan can help a day unfold. Start with the places you care about.</p><section class="itinerary-card"><div class="itinerary-top"><span class="itinerary-symbol" aria-hidden="true">▤</span><span class="mock-tag">MOCK PLAN</span></div><p class="eyebrow">A GENTLE START</p><h2>${escapeHtml(mockItinerary.title)}</h2><p>${escapeHtml(mockItinerary.note)}</p><ol>${mockItinerary.stops.map((stop) => `<li>${escapeHtml(stop)}</li>`).join("")}</ol><a class="primary-link" href="#city/hyderabad">Choose a sample city <span aria-hidden="true">→</span></a></section></div>`;
}

function itineraryMarkup() {
  if (mode === "mock") return sampleItineraryView();
  if (!cities.length) return `<div class="page-wrap simple-page"><p class="eyebrow">SMART TRIPS</p><h1>Build a plan<br /><em>around your day.</em></h1><div class="empty-panel" role="status"><h2>City data is unavailable</h2><p>Reconnect to the approved places API before generating an itinerary.</p></div></div>`;
  const city = resolveItineraryCity(cities, itineraryCityId);
  const payload = placeCache.get(city.id);
  const scopedPlaces = resolveScopedPlaces(payload?.places, city.radiusKm || 40, itineraryScope);
  const selected = scopedPlaces.filter((place) => saved.has(place.id));
  return `<div class="page-wrap simple-page"><p class="eyebrow">SMART TRIPS · ${escapeHtml(city.name.toUpperCase())}</p><h1>Build a plan<br /><em>around your day.</em></h1><p class="hero-intro">Choose approved places for your city. Unknown hours, duration, and travel remain uncertain in the plan.</p><section class="itinerary-card"><form id="trip-form"><label for="trip-city">City</label><select id="trip-city" name="city_id">${cities.map((item) => `<option value="${escapeHtml(item.id)}" ${item.id === city.id ? "selected" : ""}>${escapeHtml(item.name)}</option>`).join("")}</select><label for="trip-scope">Trip area</label><select id="trip-scope" name="trip_scope"><option value="city" ${itineraryScope === "city" ? "selected" : ""}>City (within ${city.radiusKm || 40} km)</option><option value="nearby_escapes" ${itineraryScope === "nearby_escapes" ? "selected" : ""}>Nearby escapes (up to 150 km)</option></select><label for="trip-date">Start date</label><input id="trip-date" name="start_date" type="date" required /><label for="trip-days">Trip length</label><select id="trip-days" name="days">${Array.from({ length: 7 }, (_, index) => `<option value="${index + 1}">${index + 1} ${index === 0 ? "day" : "days"}</option>`).join("")}</select><label for="duration-hours">Optional single-day duration (2–16 hours)</label><input id="duration-hours" name="duration_hours" type="number" min="2" max="16" step="1" placeholder="Leave blank for a full day" /><label for="trip-start-time">Start time (used with a duration)</label><input id="trip-start-time" name="start_time" type="time" value="09:00" /><label for="trip-stops">Stops (${selected.length} saved)</label><div id="trip-stops">${payload ? (scopedPlaces.length ? scopedPlaces.map((place) => `<label class="trip-stop"><input type="checkbox" data-trip-stop="${escapeHtml(place.id)}" ${saved.has(place.id) ? "checked" : ""} /><span>${escapeHtml(place.name)}${place.visitDurationMinutes ? ` · ${place.visitDurationMinutes} min` : " · duration unknown"}</span></label>`).join("") : '<p>No approved places are available to plan.</p>') : '<p role="status">Loading approved places for this city…</p>'}</div><button class="primary-link" type="submit" ${scopedPlaces.length ? "" : "disabled"}>Generate itinerary</button></form>${tripError ? `<p class="error-note" role="alert">${escapeHtml(tripError)}</p>` : ""}${tripResult ? itineraryResultMarkup(tripResult) : ""}<p class="source-note">Time zone: India local time (UTC+05:30). No road times are guessed.</p></section></div>`;
}

function itineraryResultMarkup(result) {
  const days = Array.isArray(result.days) ? result.days : [];
  const notes = Array.isArray(result.constraint_notes) ? result.constraint_notes : [];
  const unscheduled = Array.isArray(result.unscheduled) ? result.unscheduled : [];
  const eligibility = result.route_eligibility;
  const eligibilityMarkup = eligibility ? `<div class="route-eligibility" role="status"><strong>${eligibility.ready ? "Route evidence ready" : "Route needs verified details"}</strong><p>${eligibility.coordinates_valid_count}/${eligibility.selected_place_count} coordinates and ${eligibility.verified_duration_count}/${eligibility.selected_place_count} durations verified; ${eligibility.road_legs_verified_count} road legs verified.</p>${eligibility.blockers?.length ? `<ul>${eligibility.blockers.map((blocker) => `<li>${escapeHtml(blocker)}</li>`).join("")}</ul>` : ""}</div>` : "";
  return `<section class="trip-result" aria-live="polite"><p class="eyebrow">${escapeHtml(result.status || "proposed")} PLAN</p>${eligibilityMarkup}${days.map((day) => `<div><h3>${escapeHtml(day.date || "Day")}</h3><ol>${(day.activities || []).map((activity) => `<li><strong>${escapeHtml(activity.kind)}</strong>${activity.place_id ? ` · ${escapeHtml(activity.place_id)}` : ""}${activity.starts_at ? ` · ${escapeHtml(activity.starts_at.slice(11, 16))}` : " · time unknown"}${activity.uncertainty ? ` · ${escapeHtml(activity.uncertainty.replaceAll("_", " "))}` : ""}</li>`).join("")}</ol></div>`).join("")}${notes.map((note) => `<p>${escapeHtml(note)}</p>`).join("")}${unscheduled.length ? `<h3>Stops needing another time</h3><ul>${unscheduled.map((stop) => `<li>${escapeHtml(stop.place_id)}: ${escapeHtml(stop.reason)}</li>`).join("")}</ul>` : ""}</section>`;
}

function simpleView(type) {
  if (type === "itineraries") return itineraryMarkup();
  if (type === "social") return `<div class="page-wrap simple-page"><p class="eyebrow">TRAVEL, SHARED</p><h1>Stories make<br /><em>the map bigger.</em></h1><div class="empty-panel" role="status"><span class="empty-glyph" aria-hidden="true">◎</span><h2>Your circle starts here</h2><p>Shared trip notes are not connected yet.</p><span class="mock-tag">PREVIEW</span></div></div>`;
  const savedPlaces = cities.flatMap((city) => {
    const places = city.isMock === false ? placeCache.get(city.id)?.places || [] : city.attractions;
    return places.filter((place) => saved.has(place.id)).map((place) => ({ ...place, city }));
  });
  return `<div class="page-wrap simple-page"><p class="eyebrow">KEEP WHAT CALLS TO YOU</p><h1>A little list<br /><em>of your own.</em></h1>${savedPlaces.length ? `<div class="saved-list">${savedPlaces.map(({ city, ...place }) => `<a class="saved-card" href="#city/${encodeURIComponent(city.id)}"><span class="place-glyph" aria-hidden="true">${city.isMock === false ? "✳" : escapeHtml(place.icon)}</span><span><span class="eyebrow">${escapeHtml(city.name)} ${city.isMock === false ? "· APPROVED" : "· MOCK"}</span><strong>${escapeHtml(place.name || place.canonical_name)}</strong></span><span class="saved-heart" aria-hidden="true">♥</span></a>`).join("")}</div>` : `<div class="empty-panel" role="status"><span class="empty-glyph" aria-hidden="true">♡</span><h2>Nothing saved yet</h2><p>Save an approved place from a city guide and it will be ready to find here.</p><a class="text-link" href="#home">Explore city guides <span aria-hidden="true">→</span></a></div>`}</div>`;
}

function bindControls(view) {
  const search = document.querySelector("#city-search");
  search?.addEventListener("input", (event) => {
    query = event.target.value;
    const grid = document.querySelector("#city-grid");
    if (grid) grid.innerHTML = cityGridMarkup();
  });
  document.querySelector("[data-clear-search]")?.addEventListener("click", () => {
    query = "";
    const currentSearch = document.querySelector("#city-search");
    if (currentSearch) currentSearch.value = "";
    const grid = document.querySelector("#city-grid");
    if (grid) grid.innerHTML = cityGridMarkup();
    document.querySelector("#city-search")?.focus();
  });
  document.querySelectorAll("[data-save]").forEach((button) => button.addEventListener("click", () => {
    const id = button.dataset.save;
    if (saved.has(id)) saved.delete(id); else saved.add(id);
    render();
  }));
  document.querySelector("[data-use-samples]")?.addEventListener("click", () => {
    mode = "mock";
    cities = mockCities;
    apiError = "";
    render();
  });
  document.querySelector("[data-retry-api]")?.addEventListener("click", loadLiveCities);
  document.querySelector("[data-retry-city]")?.addEventListener("click", () => loadCityPlaces(view.city.id));
  document.querySelector("#trip-form")?.addEventListener("change", (event) => {
    if (event.target.matches("#trip-city")) {
      itineraryCityId = event.target.value;
      tripResult = null;
      tripError = "";
      render();
      return;
    }
    if (event.target.matches("#trip-scope")) {
      itineraryScope = event.target.value;
      tripResult = null;
      render();
      return;
    }
    if (event.target.matches("[data-trip-stop]")) {
      const id = event.target.dataset.tripStop;
      if (event.target.checked && document.querySelectorAll("[data-trip-stop]:checked").length > 20) {
        event.target.checked = false;
        tripError = "Choose up to 20 approved places for one itinerary.";
        render();
        return;
      }
      tripError = "";
      if (event.target.checked) saved.add(id); else saved.delete(id);
    }
  });
  document.querySelector("#trip-form")?.addEventListener("submit", submitTrip);
}

async function loadCityPlaces(cityId) {
  if (placeLoads.has(cityId)) return;
  placeLoads.add(cityId);
  placeLoadErrors.delete(cityId);
  render();
  try {
    placeCache.set(cityId, await api.cityPlaces(cityId));
  } catch {
    placeLoadErrors.set(cityId, true);
  } finally {
    placeLoads.delete(cityId);
    render();
  }
}

async function submitTrip(event) {
  event.preventDefault();
  tripError = "";
  tripResult = null;
  const form = event.currentTarget;
  const cityId = String(new FormData(form).get("city_id") || "");
  const city = cities.find((item) => item.id === cityId);
  const selected = [...form.querySelectorAll("[data-trip-stop]:checked")].map((input) => input.dataset.tripStop);
  if (!city || !selected.length || selected.length > 20) {
    tripError = selected.length > 20 ? "Choose up to 20 approved places for one itinerary." : "Choose at least one approved place before planning.";
    render();
    return;
  }
  const date = new FormData(form).get("start_date");
  const days = Number(new FormData(form).get("days"));
  const duration = String(new FormData(form).get("duration_hours") || "").trim();
  const startTime = String(new FormData(form).get("start_time") || "09:00");
  const durationHours = duration ? Number(duration) : null;
  if (durationHours !== null && (!Number.isInteger(durationHours) || durationHours < 2 || durationHours > 16 || days !== 1)) {
    tripError = "Choose a duration from 2 to 16 hours for a one-day trip, or leave duration blank for a multi-day plan.";
    render();
    return;
  }
  try {
    const input = buildItineraryPlanInput({
      cityId: city.id,
      startDate: date,
      days,
      selectedPlaceIds: selected,
      tripScope: String(new FormData(form).get("trip_scope") || "city"),
      durationHours,
      startTime,
    });
    tripResult = await api.planItinerary(input);
  } catch (error) {
    tripError = error.message;
  }
  render();
}

function render() {
  if (mode === "loading") {
    main.innerHTML = '<div class="loading-state" role="status"><span class="loading-mark" aria-hidden="true">✳</span><span>Opening your city notes…</span></div>';
    main.setAttribute("aria-busy", "true");
    return;
  }
  if (mode === "error") {
    main.innerHTML = `<section class="page-wrap empty-panel" role="alert"><h1>Live city data is unavailable.</h1><p>${escapeHtml(apiError)} Sample content is kept separate and is never shown as verified travel data.</p><button class="primary-link" data-retry-api>Retry live data</button> <button class="quiet-button" data-use-samples>Open labeled sample preview</button></section>`;
    main.setAttribute("aria-busy", "false");
    document.querySelector("[data-retry-api]")?.addEventListener("click", loadLiveCities);
    document.querySelector("[data-use-samples]")?.addEventListener("click", () => {
      mode = "mock";
      cities = mockCities;
      render();
    });
    return;
  }
  const view = getView(window.location.hash, cities);
  try {
    main.innerHTML = view.type === "home" ? homeView() : view.type === "city" ? cityView(view.city) : view.type === "not-found" ? `<div class="page-wrap simple-page"><h1>That page wandered off.</h1><a class="text-link" href="#home">Back to city guides →</a></div>` : simpleView(view.type);
  } catch {
    main.innerHTML = `<section class="page-wrap empty-panel" role="alert"><h1>This guide could not be shown.</h1><p>Please try opening the page again.</p><a class="text-link" href="#home">Return home</a></section>`;
  }
  const activeView = getView(window.location.hash, cities);
  const cityLoading = activeView.type === "city" && mode === "live" && !placeCache.has(activeView.city.id) && placeLoads.has(activeView.city.id);
  main.setAttribute("aria-busy", String(cityLoading));
  navLinks.forEach((link) => {
    const active = link.dataset.nav === view.type || (view.type === "city" && link.dataset.nav === "home");
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  });
  document.title = view.type === "city" ? `${view.city.name} — Localise` : `${view.type[0].toUpperCase()}${view.type.slice(1)} — Localise`;
  bindControls(view);
  if (view.type === "city" && mode === "live" && !placeCache.has(view.city.id) && !placeLoadErrors.has(view.city.id)) {
    void loadCityPlaces(view.city.id);
  }
  if (view.type === "itineraries" && mode === "live") {
    const city = resolveItineraryCity(cities, itineraryCityId);
    if (city && !placeCache.has(city.id) && !placeLoads.has(city.id) && !placeLoadErrors.has(city.id)) {
      void loadCityPlaces(city.id);
    }
  }
}

async function loadLiveCities() {
  mode = "loading";
  render();
  try {
    const records = await api.cities();
    if (!records.length) throw new Error("No enabled cities were returned.");
    cities = records;
    mode = "live";
    apiError = "";
  } catch {
    mode = "error";
    apiError = "The Localise API could not be reached.";
  }
  render();
}

window.addEventListener("hashchange", render);
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    if (getView(window.location.hash, cities).type !== "home") window.location.hash = "#home";
    requestAnimationFrame(() => document.querySelector("#city-search")?.focus());
  }
});
void loadLiveCities();
