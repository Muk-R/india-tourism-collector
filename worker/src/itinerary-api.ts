import { planItinerary, type Itinerary, type TripRequest } from "../../itinerary/src/index.ts";
import { adaptPublicCityPlaces, type PublicCityPlaceDto } from "../../itinerary/src/public-places-adapter.ts";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const TIME_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;

export type ItineraryPlanBody = {
  city_id: string;
  start_date: string;
  days: number;
  utc_offset: string;
  hotel_id?: string | null;
  selected_place_ids: string[];
  trip_scope?: "city" | "nearby_escapes";
  travel_mode?: "driving" | "walking" | "transit";
  duration_hours?: number;
  start_time?: string;
};

export type RouteEligibility = {
  ready: boolean;
  travel_mode_requested: "driving" | "walking" | "transit";
  travel_estimates_available: boolean;
  selected_place_count: number;
  coordinates_valid_count: number;
  verified_duration_count: number;
  opening_hours_evidence_count: number;
  road_legs_verified_count: number;
  blockers: string[];
};

export type ItineraryPlanResponse = Itinerary & {
  itinerary_id: string;
  trip_scope: "city" | "nearby_escapes";
  route_eligibility: RouteEligibility;
};

export type PublicCityPlacePlanData = {
  radiusKm: number;
  cityPlaces: PublicCityPlaceDto[];
};

export class ItineraryRequestError extends Error {
  readonly status: number;

  constructor(message: string, status = 400) {
    super(message);
    this.status = status;
  }
}

function parseBody(value: unknown): ItineraryPlanBody {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ItineraryRequestError("Request body must be a JSON object.");
  }
  const body = value as Record<string, unknown>;
  if (typeof body.city_id !== "string" || !UUID_RE.test(body.city_id)) {
    throw new ItineraryRequestError("city_id must be a UUID.");
  }
  if (typeof body.start_date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(body.start_date)) {
    throw new ItineraryRequestError("start_date must use YYYY-MM-DD format.");
  }
  const date = new Date(`${body.start_date}T00:00:00Z`);
  if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== body.start_date) {
    throw new ItineraryRequestError("start_date must be a real calendar date.");
  }
  if (!Number.isInteger(body.days) || Number(body.days) < 1 || Number(body.days) > 7) {
    throw new ItineraryRequestError("days must be an integer from 1 through 7.");
  }
  if (typeof body.utc_offset !== "string" || !/^[+-](?:0\d|1[0-3]):[0-5]\d$|^[+-]14:00$/.test(body.utc_offset)) {
    throw new ItineraryRequestError("utc_offset must be an explicit offset such as +05:30.");
  }
  if (!Array.isArray(body.selected_place_ids) || body.selected_place_ids.length < 1 || body.selected_place_ids.length > 20) {
    throw new ItineraryRequestError("selected_place_ids must contain between 1 and 20 places.");
  }
  if (body.selected_place_ids.some((id) => typeof id !== "string" || !UUID_RE.test(id))) {
    throw new ItineraryRequestError("Every selected_place_ids entry must be a UUID.");
  }
  const selectedIds = body.selected_place_ids as string[];
  if (new Set(selectedIds).size !== selectedIds.length) {
    throw new ItineraryRequestError("selected_place_ids cannot contain duplicates.");
  }
  if (body.hotel_id !== undefined && body.hotel_id !== null && (typeof body.hotel_id !== "string" || !UUID_RE.test(body.hotel_id))) {
    throw new ItineraryRequestError("hotel_id must be null or a UUID.");
  }
  if (body.hotel_id && selectedIds.includes(body.hotel_id as string)) {
    throw new ItineraryRequestError("hotel_id cannot also be a selected visit.");
  }
  if (body.trip_scope !== undefined && body.trip_scope !== "city" && body.trip_scope !== "nearby_escapes") {
    throw new ItineraryRequestError("trip_scope must be city or nearby_escapes.");
  }
  if (body.travel_mode !== undefined && !["driving", "walking", "transit"].includes(String(body.travel_mode))) {
    throw new ItineraryRequestError("travel_mode must be driving, walking, or transit.");
  }
  if (body.duration_hours !== undefined) {
    if (!Number.isInteger(body.duration_hours) || Number(body.duration_hours) < 2 || Number(body.duration_hours) > 16) {
      throw new ItineraryRequestError("duration_hours must be an integer from 2 through 16.");
    }
    if (body.days !== 1) throw new ItineraryRequestError("duration_hours is only supported for a one-day itinerary.");
  }
  if (body.start_time !== undefined && (typeof body.start_time !== "string" || !TIME_RE.test(body.start_time))) {
    throw new ItineraryRequestError("start_time must use 24-hour HH:MM format.");
  }
  if (body.start_time !== undefined && body.duration_hours === undefined) {
    throw new ItineraryRequestError("start_time requires duration_hours.");
  }
  return body as unknown as ItineraryPlanBody;
}

function addMinutes(time: string, count: number) {
  const [hours, minutes] = time.split(":").map(Number);
  const total = hours * 60 + minutes + count;
  if (total >= 24 * 60) throw new ItineraryRequestError("The requested duration ends after midnight.");
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

function buildRouteEligibility(
  selectedIds: string[],
  rows: PublicCityPlaceDto[],
  request: TripRequest,
  openingHoursEvidence: Array<{ place_id: string; status: string }>,
  travelMode: ItineraryPlanBody["travel_mode"],
): RouteEligibility {
  const selected = selectedIds.map((id) => rows.find((row) => row.place.id === id)).filter(Boolean) as PublicCityPlaceDto[];
  const coordinatesValidCount = selected.filter(({ place }) =>
    Number.isFinite(place.latitude) && place.latitude >= -90 && place.latitude <= 90 &&
    Number.isFinite(place.longitude) && place.longitude >= -180 && place.longitude <= 180
  ).length;
  const verifiedDurationCount = request.places.filter((place) => selectedIds.includes(place.id) && place.visitMinutes !== null).length;
  const openingHoursEvidenceCount = openingHoursEvidence.filter((evidence) => selectedIds.includes(evidence.place_id) && evidence.status === "parsed").length;
  // No routing provider is configured here. Null legs stay null until a dated, policy-compliant estimate is supplied.
  const roadLegsVerifiedCount = 0;
  const blockers: string[] = [];
  if (selected.length !== selectedIds.length) blockers.push("One or more selected places are not currently approved, active, and within the selected trip scope.");
  if (coordinatesValidCount !== selectedIds.length) blockers.push("One or more selected places lack validated coordinates.");
  if (verifiedDurationCount !== selectedIds.length) blockers.push("One or more selected places lack a source-verified visit duration.");
  if (openingHoursEvidenceCount !== selectedIds.length) blockers.push("Opening hours are unknown or unsupported for one or more selected places.");
  blockers.push(`No verified ${travelMode ?? "driving"} travel-time matrix is configured; travel legs remain unknown.`);
  return {
    ready: blockers.length === 0,
    travel_mode_requested: travelMode ?? "driving",
    travel_estimates_available: false,
    selected_place_count: selectedIds.length,
    coordinates_valid_count: coordinatesValidCount,
    verified_duration_count: verifiedDurationCount,
    opening_hours_evidence_count: openingHoursEvidenceCount,
    road_legs_verified_count: roadLegsVerifiedCount,
    blockers,
  };
}

export async function createPublicItineraryPlan(
  rawBody: unknown,
  loadCityPlaces: (cityId: string, placeIds: string[]) => Promise<PublicCityPlacePlanData>,
  idFactory: () => string = () => crypto.randomUUID(),
): Promise<ItineraryPlanResponse> {
  const body = parseBody(rawBody);
  const hotelId = body.hotel_id ?? `city-center:${body.city_id}`;
  const requestedIds = [...body.selected_place_ids, ...(body.hotel_id ? [body.hotel_id] : [])];
  const loaded = await loadCityPlaces(body.city_id, requestedIds);
  if (!loaded || !Number.isInteger(loaded.radiusKm) || loaded.radiusKm < 1 || loaded.radiusKm > 150 || !Array.isArray(loaded.cityPlaces)) {
    throw new Error("Public city-place query returned an invalid result.");
  }
  const tripScope = body.trip_scope ?? "city";
  const inScope = (row: PublicCityPlaceDto) => {
    const distance = row.distance_km;
    if (distance === null || !Number.isFinite(distance) || distance < 0 || distance > 150) return false;
    return tripScope === "city" ? distance <= loaded.radiusKm : distance > loaded.radiusKm;
  };
  const cityPlaces = loaded.cityPlaces.filter(inScope);
  if (body.hotel_id && !loaded.cityPlaces.some((row) => row.place.id === body.hotel_id && inScope(row)
    && ["accommodation", "lodging", "hotel", "stay"].includes(String(row.place.category ?? "").toLowerCase()))) {
    throw new ItineraryRequestError("hotel_id must identify an approved active place within this city and trip scope.", 404);
  }

  const visitDtos = cityPlaces.filter((row) => row.place.id !== body.hotel_id);
  const trip: Omit<TripRequest, "places" | "travelMinutes"> = {
    startDate: body.start_date,
    days: body.days,
    utcOffset: body.utc_offset,
    hotelId,
    selectedPlaceIds: body.selected_place_ids,
  };
  let policy: TripRequest["policy"];
  if (body.duration_hours !== undefined) {
    const dayStart = body.start_time ?? "09:00";
    policy = {
      dayStart,
      dayEnd: addMinutes(dayStart, body.duration_hours * 60),
      breakfast: null,
      lunch: null,
      rest: null,
      dinner: null,
    };
  }
  const adapted = adaptPublicCityPlaces({ trip: { ...trip, policy }, cityPlaces: visitDtos });
  const itinerary = planItinerary(adapted.request);
  const routeEligibility = buildRouteEligibility(
    body.selected_place_ids,
    visitDtos,
    adapted.request,
    adapted.sourceContext.openingHoursEvidence,
    body.travel_mode,
  );
  return {
    itinerary_id: idFactory(),
    trip_scope: tripScope,
    ...itinerary,
    route_eligibility: routeEligibility,
  };
}
