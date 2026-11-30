# Deterministic itinerary engine

This module plans locally timed, one-day and multi-day trips without UI, Worker,
database, or routing-provider dependencies. `planItinerary` accepts attraction
durations, weekday opening windows and last-entry times, a hotel, selected stop
IDs, and caller-supplied road travel minutes for each leg. `rescheduleItinerary`
rebuilds future visits after a delay from the current stop when supplied and
preserves unserved selected stops in the result or its explicit `unscheduled`
list.

Every output day contains meal and rest blocks plus timed road legs when their
travel estimate is known. Missing duration or road time is never filled with a
guessed value. Such selected stops remain visible with a reason; unknown opening
hours can be planned tentatively and are marked `unknown_hours`. Timestamps
include the caller's explicit numeric UTC offset. The schedule policy defaults
are configurable planning preferences, not sourced venue or restaurant data.

Within each open schedule slot, the engine filters out visits that cannot fit
their opening window or whose known direct return to the hotel would exceed the
day end. It then orders remaining candidates by supplied importance descending,
known road time from the current location ascending, and place ID. Missing
importance is neutral (score zero). `distanceFromHotelKm` is validated as input
but does not lower a place's priority. Unknown return travel remains tentative
and is reported as an unknown travel constraint.

`itinerary/src/public-places-adapter.ts` adapts the existing `/public/places`
`CityPlace` shape without adding API concerns to the engine. It maps place ID,
canonical name, and sourced `importance_score`; unsupported visit durations and
opening windows stay `null` and `{}`. It does not infer a hotel distance from
the DTO's city-relative `distance_km`. The returned `sourceContext.cityPlaces`
retains original coordinates, city distance, relevance/quality scores,
descriptions, and source attribution. The adapter copies supplied directed
travel estimates and fills every absent directed edge with `null`.

For OSM `payload.tags.opening_hours`, the adapter accepts only weekday tokens
(`Mo` through `Su`), comma-separated weekday selectors and ranges, semicolon
rules, same-day `HH:MM-HH:MM` periods, comma-separated intervals, and explicit
`off` or `closed` values. Unmentioned weekdays remain unknown. Multiple open
rules may target disjoint weekdays; overlapping weekday rules are treated as
ambiguous. An explicit closed rule sets only its named weekdays closed. Public
holiday/school holiday selectors, sunrise/sunset, overnight
periods, comments/conditions, malformed values, and conflicting OSM source
values are not interpreted. They produce unknown hours and an
`openingHoursEvidence` entry with the raw tag, parse status, reason, and source
attribution. The original payload remains intact in `sourceContext.cityPlaces`.

`itinerary/test/fixtures.ts` contains invented mock places and road times for
tests only. They are not collected or verified tourism data.

## Contract mapping request

The planned OpenAPI `ItineraryRequest` currently supplies city, dates, days,
hotel ID, selected place IDs, and travel mode. Integration should add (or define
a provider that supplies) each selected place's visit duration and weekday
opening windows/last-entry, the hotel's and places' location identifiers, an
estimate and uncertainty/source marker for every road leg, and the trip's local
UTC offset. The current `Itinerary` activity shape maps the scheduled
`place_id`, `kind`, ISO timestamps, and `travel_minutes_from_previous`; it needs
an uncertainty field and an explicit unscheduled-selected-stops/constraint
section so partial plans cannot hide selected attractions. No shared contract
was changed in this worktree.

## Local tests

Run from the repository root with Node 26 or newer:

```powershell
node --experimental-strip-types --disable-warning=MODULE_TYPELESS_PACKAGE_JSON --test itinerary/test/itinerary.test.mjs itinerary/test/public-places-adapter.test.mjs
```
