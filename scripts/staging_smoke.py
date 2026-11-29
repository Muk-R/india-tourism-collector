#!/usr/bin/env python3
"""Read-only post-import check for the configured staging Supabase project."""

import json
import os
import urllib.parse
import urllib.request
from urllib.parse import urlparse


def main():
    base = os.environ["STAGING_SUPABASE_URL"].rstrip("/")
    secret = os.environ["STAGING_SUPABASE_SECRET_KEY"]
    project_ref = os.environ["STAGING_SUPABASE_PROJECT_REF"]
    host = urlparse(base).hostname
    if host != f"{project_ref}.supabase.co":
        raise SystemExit("staging Supabase URL does not match STAGING_SUPABASE_PROJECT_REF")
    query = urllib.parse.urlencode(
        {"select": "id,name,latitude,longitude", "name": "eq.Hyderabad", "country_code": "eq.IN"}
    )
    headers = {"apikey": secret}
    if not secret.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {secret}"
    request = urllib.request.Request(
        f"{base}/rest/v1/tourism_cities?{query}", headers=headers
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        rows = json.loads(response.read())
    if len(rows) != 1:
        raise SystemExit(f"staging smoke failed: expected one Hyderabad row, found {len(rows)}")
    print(json.dumps({"stage": "staging-read-smoke", "matched_rows": len(rows), "city": rows[0]["name"]}))


if __name__ == "__main__":
    main()
