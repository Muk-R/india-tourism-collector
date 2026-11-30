import type { Place, TimeWindow, TripRequest } from "./index.ts";

export type PublicSourceAttributionDto = {
  source_name?: string;
  source_id?: string;
  source_url?: string | null;
  attribution?: string | null;
  license?: string | null;
  payload?: unknown;
  [field: string]: unknown;
};

/** API-neutral subset of the existing OpenAPI CityPlace/Place response. */
export type PublicCityPlaceDto = {
  distance_km: number | null;
  relevance_score?: number | null;
  place: {
    id: string;
    canonical_name: string;
    latitude: number;
    longitude: number;
    importance_score?: number | null;
    quality_score?: number | null;
    sources?: PublicSourceAttributionDto[];
    [field: string]: unknown;
  };
  [field: string]: unknown;
};

export type PublicPlacesTripInput = {
  trip: Omit<TripRequest, "places" | "travelMinutes">;
  cityPlaces: PublicCityPlaceDto[];
  /** Directed road estimates already obtained by the caller; absent legs stay null. */
  travelMinutes?: Record<string, number | null>;
};

export type PublicPlacesTripContext = {
  request: TripRequest;
  /** Original DTO rows retain coordinates, relevance, quality, attribution, and source payloads. */
  sourceContext: {
    cityPlaces: PublicCityPlaceDto[];
    openingHoursEvidence: OpeningHoursEvidence[];
  };
};

export type OpeningHoursEvidence = {
  place_id: string;
  status: "parsed" | "missing" | "unsupported" | "conflicting";
  raw: unknown;
  sources: Array<Pick<PublicSourceAttributionDto, "source_name" | "source_id" | "source_url" | "attribution" | "license">>;
  reason?: string;
};

const edgeKey = (from: string, to: string) => `${from}->${to}`;

const DAY_NUMBER: Record<string, number> = { Mo: 1, Tu: 2, We: 3, Th: 4, Fr: 5, Sa: 6, Su: 0 };
const DAY_TOKEN = "(?:Mo|Tu|We|Th|Fr|Sa|Su)";
const DAY_SELECTOR = new RegExp(`^${DAY_TOKEN}(?:-${DAY_TOKEN})?(?:,${DAY_TOKEN}(?:-${DAY_TOKEN})?)*$`);
const PERIOD = /^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$/;

type ParsedHours = { supported: true; openingHours: Place["openingHours"] } | { supported: false; reason: string };

function expandDaySelector(selector: string): number[] | undefined {
  if (!DAY_SELECTOR.test(selector)) return undefined;
  const days = new Set<number>();
  for (const range of selector.split(",")) {
    const [from, to] = range.split("-");
    if (!to) {
      days.add(DAY_NUMBER[from]);
      continue;
    }
    let day = DAY_NUMBER[from];
    const end = DAY_NUMBER[to];
    while (true) {
      days.add(day);
      if (day === end) break;
      day = (day + 1) % 7;
    }
  }
  return [...days];
}

/** Parse only weekday selectors, same-day HH:MM periods, semicolon rules, and explicit closed markers. */
function parseOsmOpeningHours(raw: string): ParsedHours {
  if (!raw.trim()) return { supported: false, reason: "Opening-hours text is empty." };
  if (/[#()]/.test(raw)) return { supported: false, reason: "Comments or parenthetical conditions are unsupported." };

  const hours: Place["openingHours"] = {};
  const seenDays = new Set<number>();
  const rules = raw.split(";");
  for (const untrimmed of rules) {
    const rule = untrimmed.trim();
    if (!rule) return { supported: false, reason: "Empty semicolon rule is unsupported." };
    const tokens = rule.split(/\s+/);
    let days = [0, 1, 2, 3, 4, 5, 6];
    let bodyTokens = tokens;
    if (DAY_SELECTOR.test(tokens[0])) {
      days = expandDaySelector(tokens[0])!;
      bodyTokens = tokens.slice(1);
    } else if (tokens.length > 1 && !/^(?:off|closed)$/i.test(tokens[0])) {
      return { supported: false, reason: `Unsupported day selector or modifier in rule: ${rule}` };
    }

    const body = bodyTokens.join(" ");
    if (/^(?:off|closed)$/i.test(body)) {
      for (const day of days) {
        if (seenDays.has(day)) return { supported: false, reason: `Overlapping weekday rules are unsupported: ${rule}` };
        seenDays.add(day);
        hours[day] = [];
      }
      continue;
    }
    if (!body || /(?:PH|SH|sunrise|sunset|open|appointment|unknown)/i.test(body)) {
      return { supported: false, reason: `Unsupported opening-hours rule: ${rule}` };
    }
    const periods = body.split(",").map((period) => {
      const match = PERIOD.exec(period.trim());
      if (!match) return undefined;
      const openMinutes = Number(match[1]) * 60 + Number(match[2]);
      const closeMinutes = Number(match[3]) * 60 + Number(match[4]);
      if (closeMinutes <= openMinutes) return undefined;
      return { open: `${match[1]}:${match[2]}`, close: `${match[3]}:${match[4]}` };
    });
    const validPeriods = periods.filter((period): period is TimeWindow => period !== undefined);
    if (validPeriods.length !== periods.length) {
      return { supported: false, reason: `Unsupported, malformed, or overnight time period in rule: ${rule}` };
    }
    for (const day of days) {
      if (seenDays.has(day)) return { supported: false, reason: `Overlapping weekday rules are unsupported: ${rule}` };
      seenDays.add(day);
      hours[day] = [...validPeriods].sort((a, b) => a.open.localeCompare(b.open));
    }
  }
  return { supported: true, openingHours: hours };
}

function objectRecord(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}

function openingHoursFromSources(placeId: string, sources: PublicSourceAttributionDto[]) {
  const osmSources = sources.filter((source) => source.source_name?.toLowerCase() === "openstreetmap");
  const tagged = osmSources.flatMap((source) => {
    const tags = objectRecord(objectRecord(source.payload)?.tags);
    return tags && Object.prototype.hasOwnProperty.call(tags, "opening_hours") ? [{ source, raw: tags.opening_hours }] : [];
  });
  const provenance = (source: PublicSourceAttributionDto) => ({
    source_name: source.source_name,
    source_id: source.source_id,
    source_url: source.source_url,
    attribution: source.attribution,
    license: source.license,
  });
  if (!tagged.length) {
    return {
      openingHours: {} as Place["openingHours"],
      evidence: { place_id: placeId, status: "missing" as const, raw: null, sources: osmSources.map(provenance) },
    };
  }
  const rawValues = [...new Set(tagged.map(({ raw }) => typeof raw === "string" ? `string:${raw}` : `other:${JSON.stringify(raw)}`))];
  if (rawValues.length > 1) {
    return {
      openingHours: {} as Place["openingHours"],
      evidence: { place_id: placeId, status: "conflicting" as const, raw: tagged.map(({ raw }) => raw), sources: tagged.map(({ source }) => provenance(source)), reason: "OSM sources contain conflicting opening-hours values." },
    };
  }
  const [{ raw }] = tagged;
  if (typeof raw !== "string") {
    return {
      openingHours: {} as Place["openingHours"],
      evidence: { place_id: placeId, status: "unsupported" as const, raw, sources: tagged.map(({ source }) => provenance(source)), reason: "OSM opening_hours tag is not text." },
    };
  }
  const parsed = parseOsmOpeningHours(raw);
  return parsed.supported
    ? { openingHours: parsed.openingHours, evidence: { place_id: placeId, status: "parsed" as const, raw, sources: tagged.map(({ source }) => provenance(source)) } }
    : { openingHours: {} as Place["openingHours"], evidence: { place_id: placeId, status: "unsupported" as const, raw, sources: tagged.map(({ source }) => provenance(source)), reason: parsed.reason } };
}

/**
 * Adapt existing public tourism rows without converting data-quality fields to
 * itinerary facts. Unsupported duration and hours remain unknown; road legs are
 * copied only when supplied and every missing directed edge is explicitly null.
 */
export function adaptPublicCityPlaces(input: PublicPlacesTripInput): PublicPlacesTripContext {
  const openingHoursEvidence: OpeningHoursEvidence[] = [];
  const places: Place[] = input.cityPlaces.map(({ place }) => {
    const result = openingHoursFromSources(place.id, place.sources ?? []);
    openingHoursEvidence.push(result.evidence);
    const duration = Number(place.visit_duration_minutes);
    const durationSource = typeof place.visit_duration_source_url === "string"
      ? place.visit_duration_source_url
      : "";
    let visitMinutes: number | null = null;
    try {
      const sourceUrl = new URL(durationSource);
      if (
        place.visit_duration_verified === true &&
        Number.isInteger(duration) && duration >= 1 && duration <= 1440 &&
        sourceUrl.protocol === "https:"
      ) visitMinutes = duration;
    } catch {
      // Missing or malformed provenance keeps the duration unknown.
    }
    return {
      id: place.id,
      name: place.canonical_name,
      visitMinutes,
      openingHours: result.openingHours,
      importance: place.importance_score ?? null,
    };
  });

  const locations = [...new Set([input.trip.hotelId, ...places.map((place) => place.id)])];
  const travelMinutes: Record<string, number | null> = {};
  for (const from of locations) {
    for (const to of locations) {
      if (from !== to) {
        const key = edgeKey(from, to);
        travelMinutes[key] = input.travelMinutes?.[key] ?? null;
      }
    }
  }

  const { cityPlaces, trip } = input;
  return {
    request: { ...trip, places, travelMinutes },
    sourceContext: { cityPlaces, openingHoursEvidence },
  };
}
