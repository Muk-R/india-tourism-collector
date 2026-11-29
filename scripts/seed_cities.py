#!/usr/bin/env python3
"""Import curated or GeoNames cities into Supabase, idempotently."""

import argparse
import csv
import io
import json
import os
import urllib.parse
import urllib.request
import zipfile


URL = "https://download.geonames.org/export/dump/cities500.zip"
COLS = [
    "geonameid", "name", "asciiname", "alternatenames", "latitude", "longitude",
    "feature_class", "feature_code", "country_code", "cc2", "admin1", "admin2",
    "admin3", "admin4", "population", "elevation", "dem", "timezone", "modification_date",
]


def fetch(url, *, data=None, headers=None, method=None):
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(request, timeout=180) as response:
        return response.status, response.read()


def read_curated_csv(path, limit):
    with open(path, encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    return [
        {
            "name": row["name"],
            "state_name": row.get("state_name") or None,
            "latitude": float(row["latitude"]),
            "longitude": float(row["longitude"]),
            "population": int(row["population"]) if row.get("population") else None,
            "city_source": "curated",
            "country_code": "IN",
            "radius_km": 40,
        }
        for row in rows[:limit]
    ]


def read_geonames(limit):
    _, payload = fetch(URL, headers={"User-Agent": "IndiaTourismCitySeeder/1.0"})
    archive = zipfile.ZipFile(io.BytesIO(payload))
    records = []
    for line in io.TextIOWrapper(archive.open(archive.namelist()[0]), encoding="utf-8"):
        values = line.rstrip("\n").split("\t")
        if len(values) < len(COLS) or values[8] != "IN" or values[6] != "P":
            continue
        try:
            latitude, longitude = float(values[4]), float(values[5])
        except ValueError:
            continue
        records.append(
            {
                "geonames_id": int(values[0]),
                "name": values[1],
                "latitude": latitude,
                "longitude": longitude,
                "population": int(values[14] or 0),
                "city_source": "GeoNames",
                "country_code": "IN",
                "radius_km": 40,
                "state_name": values[10] or None,
            }
        )
    records.sort(key=lambda city: city["population"], reverse=True)
    unique = []
    seen = set()
    for city in records:
        key = (city["name"].lower(), round(city["latitude"], 2), round(city["longitude"], 2))
        if key in seen:
            continue
        seen.add(key)
        unique.append(city)
        if len(unique) == limit:
            break
    return unique


def auth_headers(secret_key, *, json_body=False):
    headers = {"apikey": secret_key}
    if json_body:
        headers["Content-Type"] = "application/json"
        headers["Prefer"] = "resolution=merge-duplicates,return=minimal"
    if not secret_key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {secret_key}"
    return headers


def import_cities(cities, supabase_url, secret_key):
    root = supabase_url.rstrip("/") + "/rest/v1/tourism_cities"
    for city in cities:
        body = json.dumps([city]).encode()
        headers = auth_headers(secret_key, json_body=True)
        if city.get("geonames_id") is not None:
            status, _ = fetch(
                root + "?on_conflict=geonames_id", data=body, headers=headers, method="POST"
            )
        else:
            state_filter = "is.null" if city.get("state_name") is None else "eq." + city["state_name"]
            query = urllib.parse.urlencode(
                {
                    "select": "id",
                    "name": "eq." + city["name"],
                    "state_name": state_filter,
                    "country_code": "eq." + city.get("country_code", "IN"),
                    "limit": "1",
                }
            )
            status, existing = fetch(
                root + "?" + query,
                headers=auth_headers(secret_key),
                method="GET",
            )
            rows = json.loads(existing)
            if rows:
                city_id = urllib.parse.quote(rows[0]["id"], safe="")
                status, _ = fetch(
                    root + "?id=eq." + city_id,
                    data=body,
                    headers=headers,
                    method="PATCH",
                )
            else:
                status, _ = fetch(root, data=body, headers=headers, method="POST")
        print("Upserted", city["name"], "HTTP", status)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--supabase-url", default=os.environ.get("SUPABASE_URL"))
    parser.add_argument(
        "--supabase-secret-key", "--service-role-key", dest="supabase_secret_key",
        default=os.environ.get("SUPABASE_SECRET_KEY"),
    )
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--csv")
    parser.add_argument("--dry-run", action="store_true", help="validate and summarize without network access")
    args = parser.parse_args()
    if not 1 <= args.limit <= 500:
        parser.error("--limit must be between 1 and 500")
    if args.dry_run and not args.csv:
        parser.error("--dry-run requires --csv; it does not fetch the GeoNames archive")
    cities = read_curated_csv(args.csv, args.limit) if args.csv else read_geonames(args.limit)
    if not cities:
        raise SystemExit("No city records found")
    if args.dry_run:
        print(json.dumps({"would_upsert": len(cities), "cities": [city["name"] for city in cities]}))
        return
    if not args.supabase_url or not args.supabase_secret_key:
        parser.error("Set SUPABASE_URL and SUPABASE_SECRET_KEY, or pass the corresponding options")
    import_cities(cities, args.supabase_url, args.supabase_secret_key)
    print("Imported", len(cities), "cities. Review city list before running collection.")


if __name__ == "__main__":
    main()
