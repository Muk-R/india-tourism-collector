import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seed_cities


class SeedCityTests(unittest.TestCase):
    def test_existing_curated_city_is_patched_instead_of_duplicated(self):
        calls = []

        def fake_fetch(url, *, data=None, headers=None, method=None):
            calls.append((url, method, json.loads(data) if data else None, headers))
            if method == "GET":
                return 200, b'[{"id":"city-id"}]'
            return 204, b""

        with patch.object(seed_cities, "fetch", side_effect=fake_fetch):
            seed_cities.import_cities(
                [{"name": "Hyderabad", "state_name": "Telangana", "country_code": "IN"}],
                "https://staging-project.supabase.co", "sb_secret_test",
            )

        self.assertEqual([call[1] for call in calls], ["GET", "PATCH"])
        filters = parse_qs(urlparse(calls[0][0]).query)
        self.assertEqual(filters["name"], ["eq.Hyderabad"])
        self.assertTrue(calls[1][0].endswith("?id=eq.city-id"))
        self.assertEqual(calls[1][3]["apikey"], "sb_secret_test")

    def test_new_curated_city_is_inserted_after_lookup(self):
        calls = []

        def fake_fetch(url, *, data=None, headers=None, method=None):
            calls.append(method)
            return (200, b"[]") if method == "GET" else (201, b"")

        with patch.object(seed_cities, "fetch", side_effect=fake_fetch):
            seed_cities.import_cities(
                [{"name": "Hyderabad", "state_name": None}],
                "https://staging-project.supabase.co", "sb_secret_test",
            )
        self.assertEqual(calls, ["GET", "POST"])

    def test_geonames_rows_keep_the_unique_id_upsert_path(self):
        calls = []

        def fake_fetch(url, *, data=None, headers=None, method=None):
            calls.append((url, method))
            return 204, b""

        with patch.object(seed_cities, "fetch", side_effect=fake_fetch):
            seed_cities.import_cities(
                [{"geonames_id": 123, "name": "Hyderabad"}],
                "https://staging-project.supabase.co", "sb_secret_test",
            )
        self.assertEqual(calls[0][1], "POST")
        self.assertIn("on_conflict=geonames_id", calls[0][0])

    def test_dry_run_without_csv_refuses_network_geonames_fetch(self):
        with patch.object(sys, "argv", ["seed_cities.py", "--dry-run"]):
            with patch.object(seed_cities, "read_geonames", side_effect=AssertionError("network called")):
                with self.assertRaises(SystemExit):
                    seed_cities.main()


if __name__ == "__main__":
    unittest.main()
