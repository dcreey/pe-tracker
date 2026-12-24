"""sitemap.xml: one URL (the app is a single page; views live in the URL), lastmod = data build date.
Run: mise exec -- uv run python -m unittest tests.test_sitemap"""
import re
import unittest
from pathlib import Path

from pipeline import storage

WEB = Path(__file__).resolve().parent.parent / "web"


class Sitemap(unittest.TestCase):
    def test_generated(self):
        xml = storage.sitemap_xml("2026-10-08")
        self.assertEqual(re.findall(r"<loc>(.*?)</loc>", xml), ["https://who-owns-it.usefulailab.org/"])
        self.assertEqual(re.findall(r"<lastmod>(.*?)</lastmod>", xml), ["2026-10-08"])
        self.assertNotIn("?", "".join(re.findall(r"<loc>(.*?)</loc>", xml)))

    def test_bad_date_refused(self):
        with self.assertRaises(SystemExit):
            storage.sitemap_xml("yesterday")

    def test_static_copy_matches_shape(self):
        xml = (WEB / "sitemap.xml").read_text()
        self.assertRegex(xml, r"<lastmod>\d{4}-\d{2}-\d{2}</lastmod>")
        self.assertEqual(len(re.findall("<url>", xml)), 1)

    def test_robots_and_llms_name_the_sitemap(self):
        url = storage.SITE + "/sitemap.xml"
        self.assertIn(f"Sitemap: {url}", (WEB / "robots.txt").read_text())
        self.assertIn(url, (WEB / "llms.txt").read_text())

    @unittest.skipUnless((storage.paths.OUT / "data" / "meta.json").exists(), "no built data")
    def test_push_copy_includes_sitemap(self):
        import shutil
        out = storage.stamped_web()
        try:
            self.assertRegex((out / "sitemap.xml").read_text(), r"<lastmod>\d{4}-\d{2}-\d{2}</lastmod>")
        finally:
            shutil.rmtree(out)


if __name__ == "__main__":
    unittest.main()
