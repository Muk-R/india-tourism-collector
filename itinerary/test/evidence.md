# Itinerary engine verification evidence

- Command: `node --experimental-strip-types --disable-warning=MODULE_TYPELESS_PACKAGE_JSON --test itinerary/test/itinerary.test.mjs`
- Original engine milestone: 12 tests passed, 0 failed.
- Coverage includes single- and multi-day hotel trips, a mock 150 km corridor stop, closed and last-entry constraints, explicit unknown duration/hours/travel behavior, meals and rest, impossible meal and return constraints, deterministic output, rescheduling, and 40 fixed-seed generated scenarios.
- `git diff --check`: passed.
- All tourism-like places and road times are invented test fixtures. No real tourism data was collected or verified.
- The itinerary worker's `npm run typecheck` is unavailable because its local `tsc` is not installed; dependencies were not downloaded.

## Scheduling objective follow-on

- Command: `node --experimental-strip-types --disable-warning=MODULE_TYPELESS_PACKAGE_JSON --test itinerary/test/itinerary.test.mjs`
- Result: 19 tests passed, 0 failed, including 40 fixed-seed generated scenarios.
- New regressions cover high-importance remote stops within known return feasibility, rejection of known infeasible hotel returns, neutral unknown importance, equal opening/last-entry/closing boundaries, unknown return uncertainty, and a delay that crosses the day end.
- `git diff --check`: passed before commit `a0204d1`.
- `npm.cmd run typecheck` from `worker`: blocked because `tsc` is not installed (`'tsc' is not recognized`). No dependencies were downloaded.

## Public places adapter follow-on

- Adapter maps API `place.id`, `canonical_name`, and `importance_score` into `TripRequest`; duration and opening-hours fields remain unknown.
- The unmodified `CityPlace` DTO rows are returned in `sourceContext.cityPlaces`, preserving coordinates, city-relative distance, relevance/quality data, descriptions, and source attribution.
- The adapter uses only explicitly supplied directed road estimates. Every missing hotel/place route is added with a `null` estimate; city-relative distance is not treated as hotel distance.
- Command: `node --experimental-strip-types --disable-warning=MODULE_TYPELESS_PACKAGE_JSON --test itinerary/test/itinerary.test.mjs itinerary/test/public-places-adapter.test.mjs`
- Result: 23 tests passed, 0 failed, including 4 adapter tests and 40 fixed-seed scenarios.
- `git diff --check`: passed before commit.
- `npm run typecheck` remains unavailable in the itinerary worker worktree; the adapter sources were later statically checked with the existing TypeScript compiler from the backend worktree.

## Conservative OSM opening-hours parsing

- Source shape inspected: public `CityPlace.place.sources[]`; OSM `payload` retains the raw element and tags at `payload.tags`.
- Supported subset: weekday selectors/ranges (`Mo`–`Su`), semicolon-separated rules over disjoint weekdays, same-day `HH:MM-HH:MM` periods, comma-separated intervals, and explicit `off`/`closed`. Unmentioned weekdays remain unknown; overlapping weekday rules are treated as ambiguous.
- Unsupported/unknown: PH/SH or other modifiers, sunrise/sunset, overnight or malformed periods, comments/conditions, missing or non-text values, overlapping weekday rules, and conflicting OSM values. Raw values and source attribution remain in `sourceContext.openingHoursEvidence` and original DTO payloads.
- Full command: `node --experimental-strip-types --disable-warning=MODULE_TYPELESS_PACKAGE_JSON --test itinerary/test/itinerary.test.mjs itinerary/test/public-places-adapter.test.mjs`
- Result: 31 tests passed, 0 failed, including scheduling against parsed windows.
- `git diff --check`: passed.
- Static typecheck: passed with `--strict --noEmit --target ES2022 --module ESNext --moduleResolution Bundler --skipLibCheck` against `itinerary/src/index.ts` and `itinerary/src/public-places-adapter.ts`, using the existing backend-worktree TypeScript package; no dependencies were added.
