"""Unit tests for bug fixes and edge cases (no network access).
Run: mise exec -- uv run python -m unittest -v tests.test_edge_cases"""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import candidates, geocode, licenses, paths, scrape, storage


class EdgeCases(unittest.TestCase):
    def test_candidates_strength_does_not_leak_across_matches(self):
        vendor_rx = re.compile(r"$^")
        # First strong-cue match is a single word ("Horizon"), downgraded to weak;
        # the second strong-cue match ("Silver Oak Partners") must stay strong.
        text = "This site is operated by Horizon. Also operated by Silver Oak Partners."
        got = {c["name"]: c["strength"] for c in candidates.extract(text, "Sunny Smiles", vendor_rx)}
        self.assertEqual(got["Horizon"], "weak")
        self.assertEqual(got["Silver Oak Partners"], "strong")

        # First weak-cue legal entity is near the practice name -> upgraded to medium;
        # a distant weak-cue legal entity in the same text must remain weak.
        filler = " word" * 120
        text2 = f"Sunny Oak Dental and First Holdco, LLC share a notice.{filler} Unrelated Mention: Far Away Corp."
        got2 = {c["name"]: c["strength"] for c in candidates.extract(text2, "Sunny Oak Dental", vendor_rx)}
        self.assertEqual(got2["First Holdco, LLC"], "medium")
        self.assertEqual(got2["Far Away Corp"], "weak")

    def test_candidates_email_own_domain_case_insensitive(self):
        vendor_rx = re.compile(r"$^")
        text = "Contact info@OakTreeVet.com or legal@outsidegroup.example for privacy requests."
        names = [c["name"] for c in candidates.extract(text, "Oak Tree Vet", vendor_rx, website="HTTPS://WWW.OakTreeVet.COM/")]
        self.assertNotIn("oaktreevet.com", names)
        self.assertIn("outsidegroup.example", names)

    def test_licenses_empty_city_and_zip_do_not_match(self):
        idx = {("ada", "smith"): [{"first_name": "ADA", "last_name": "SMITH", "zip": "", "city": "", "license_status": "EXPIRED", "expiration_date": "01/01/2020"}]}
        row = {"name": "Dr. Ada Smith, DDS", "state": "IL", "industry": "dentist", "zip": "", "city": ""}
        self.assertEqual(licenses.lapsed_note(row, idx), "")

    def test_size_gate_does_not_skip_prefix_paths(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            big_a = root / "file.bin"
            big_b = root / "file"
            big_a.write_bytes(b"x" * 20)
            big_b.write_bytes(b"x" * 20)
            fake_trees = [storage.Tree(root, "gs://site-bucket/data", [])]
            with (mock.patch.object(storage, "trees", return_value=fake_trees),
                  mock.patch.object(storage, "MAX_FILE", 10),
                  mock.patch("yaml.safe_load", return_value={"buckets": {"site": "site-bucket"}})):
                with self.assertRaises(SystemExit) as ctx:
                    storage.size_gate()
            msg = str(ctx.exception)
            self.assertIn(str(big_a), msg)
            self.assertIn(str(big_b), msg)

    def test_render_thin_targeted_ids_skips_dns_probe(self):
        with tempfile.TemporaryDirectory() as td:
            web_dir = Path(td) / "web"
            web_dir.mkdir()
            rec = {"v": 4, "id": "dentist:1", "website": "https://dead.example", "status": "failed",
                   "rendered": False, "thin": False, "pages": [], "coverage": {"privacy": False, "terms": False, "about": False}}
            (web_dir / "a.json").write_text(json.dumps(rec))
            with (mock.patch.object(paths, "RAW", Path(td)),
                  mock.patch.object(scrape, "_resolves", side_effect=AssertionError("should not probe DNS"))):
                improved = scrape.render_thin(ids={"dentist:999"})
            self.assertEqual(improved, 0)

    def test_geocode_miles(self):
        self.assertEqual(geocode.miles(39.8, -89.64, 39.8, -89.64), 0.0)
        dist = geocode.miles(39.7817, -89.6501, 41.8781, -87.6298)  # Springfield to Chicago
        self.assertTrue(170 < dist < 190, dist)


if __name__ == "__main__":
    unittest.main()
