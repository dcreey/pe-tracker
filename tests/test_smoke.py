"""Smoke tests (lab rule 26): the whole pipeline, fetch to the files the site reads, on a small made-up world
(tests/smoke_fixtures.py). They run the pipeline's own code, every DuckDB query included, and check actual values, so
an upgrade of duckdb, polars, pyarrow or httpx that changes an answer fails here. No website is contacted.

Run: mise exec -- uv run python -m unittest tests.test_smoke
DuckDB's httpfs and spatial extensions must be installed (free; the first run installs them if they aren't)."""

import contextlib
import datetime
import io
import json
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
import polars as pl
import yaml

from pipeline import __main__ as cli
from pipeline import closure, cms, nppes, overture, paths, pecos, storage
from pipeline.region import Region

from . import smoke_fixtures as fx

REAL_LOOKUP = socket.getaddrinfo


def _lookup(host, *args, **kw):
    if host == "127.0.0.1":
        return REAL_LOOKUP(host, *args, **kw)
    if host in fx.DEAD:
        raise socket.gaierror(8, "nodename nor servname provided, or not known")
    return []  # the name exists, but Python can't connect to it: nothing here can reach the internet


class Smoke(unittest.TestCase):
    """setUpClass runs every step in order, as the command line would; each test then checks one step's results."""

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(contextlib.redirect_stdout(io.StringIO()))  # the steps' progress messages
        cls.tmp = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.addClassCleanup(socket.setdefaulttimeout, socket.getdefaulttimeout())  # some steps change it
        cls.world = fx.World()
        cls.addClassCleanup(cls.world.close)

        data, config = cls.tmp / "data", cls.tmp / "config"
        shutil.copytree(paths.CONFIG, config)
        firms = yaml.safe_load((config / "pe_firms.yaml").read_text())
        (config / "pe_firms.yaml").write_text(yaml.safe_dump({**firms, "firms": fx.FIRMS}))
        for target, name, value in [
            (paths, "DATA", data), (paths, "RAW", data / "raw"), (paths, "STAGED", data / "staged"), (paths, "OUT", data / "out"),
            (paths, "SHARED", data / "staged" / "_shared"), (paths, "CONFIG", config),
            (cms, "PAGE", 2), (pecos, "PAGE", 2),  # small pages, so the paging code runs
            (overture, "PLACES", str(cls.tmp / "overture" / "{release}" / "theme=places" / "type=place" / "*")),
            (httpx.HTTPTransport, "handle_request", cls.world.transport(httpx.HTTPTransport.handle_request)),
            (socket, "getaddrinfo", _lookup),
        ]:
            cls.enterClassContext(mock.patch.object(target, name, value))
        fx.write_places(cls.tmp / "overture")
        fx.write_nppes(paths.RAW / "nppes")

        il, oh = Region.load("il"), Region.load("oh")
        for r in ("il", "oh"):
            cls.pipeline("fetch", "geocode", region=r)
        cls.placed = {r["id"]: r for r in pl.read_parquet(il.staged / "facilities.parquet").iter_rows(named=True)}
        cls.geocoder_calls = cls.count("geocoding.geo.census.gov")
        cls.pipeline("geocode")  # again: every address is already in the cache
        cls.geocoder_calls_again = cls.count("geocoding.geo.census.gov")
        for r in ("il", "oh"):
            cls.pipeline("scrape", "--limit", "0", region=r)
        cls.pipeline("licenses")
        cls.dental, cls.dental_oh = nppes.build_il(il), nppes.build_il(oh)
        fx.zip_nppes(paths.RAW / "nppes")
        cls.npi_status = nppes.build_status()
        cls.pipeline("classify")
        cls.first = pl.read_parquet(il.staged / "facilities.parquet")
        cls.pipeline("classify")  # again: starts by putting back what the first run removed
        cls.second = pl.read_parquet(il.staged / "facilities.parquet")
        cls.pipeline("classify", region="oh")
        cls.pipeline("build")
        cls.il = il
        cls.out = paths.OUT / "data"
        cls.facilities = {r["id"]: r for f in (cls.out / "z3").glob("*.json") for r in json.loads(f.read_text())}

    @staticmethod
    def pipeline(*args, region="il"):
        with mock.patch.object(sys, "argv", ["pipeline", *args, "--region", region]):
            cli.main()

    @classmethod
    def count(cls, host):
        return sum(1 for _, h, _ in cls.world.calls if h == host)

    def read(self, name):
        return json.loads((self.out / name).read_text())

    def assertHas(self, row, **want):
        self.assertEqual({k: row[k] for k in want}, want)

    # ---- collecting ----
    def test_only_made_up_sources_were_used(self):
        self.assertEqual(self.world.unexpected, [])
        self.assertTrue(paths.DATA.is_relative_to(self.tmp))

    def test_overture_query_keeps_the_right_places(self):
        df = pl.read_parquet(paths.RAW / "overture" / f"{fx.RELEASE}_IL.parquet").sort("id")
        self.assertEqual(df["id"].to_list(), sorted([f"d{i}" for i in range(1, 11)] + ["v1", "v2", "v3"]))
        self.assertEqual(df.columns, ["id", "name", "category", "website", "phone", "address", "city", "zip", "lat", "lon", "confidence",
                                      "brand", "operating_status", "email", "phones", "alternates"])
        self.assertHas(df.row(by_predicate=pl.col("id") == "d1", named=True), name="Capital Smiles", category="dental_clinic",
                       website="https://capitalsmiles.example/", phone="+12175550110", phones=["+12175550110"], address="10 First St",
                       city="Springfield", zip="62701-1234", lat=39.80, lon=-89.64, confidence=0.9, brand=None, alternates=None)
        self.assertEqual(pl.read_parquet(paths.RAW / "overture" / f"{fx.RELEASE}_OH.parquet")["id"].to_list(), ["o1"])

    def test_cms_and_owner_records_are_joined(self):
        self.assertHas(self.placed["nursing_home:145001"], name="Maple Grove Nursing", zip="62701", profit_status="profit", size=120,
                       size_unit="beds", rating=4.0, chain="ACORN SENIOR LIVING", chain_size=40, ownership_known=True,
                       owners=[{"name": "ACORN HOLDINGS LLC", "role": "owner", "pct": 100.0, "since": "01/01/2010", "flags": ["holding_company"]}])
        self.assertHas(self.placed["nursing_home:145002"], rating=None)
        self.assertHas(self.placed["hospice:141001"], owners=[{"name": "QUIET HARBOR LLC", "role": "owner", "pct": 62.5, "since": "2010-01-01",
                                                               "flags": ["private_equity"]}])
        self.assertHas(self.placed["veterinarian:v2"], industry="veterinarian", owners=[])  # filed as a groomer, named as a vet
        national = {(i, k): n for i, k, n in pl.read_parquet(paths.SHARED / "owner_national.parquet").iter_rows()}
        self.assertEqual(national, {("hospice", "quiet-harbor"): 1, ("home_health", "northstar-care"): 3, ("nursing_home", "acorn"): 1})
        self.assertHas(self.placed["dentist:d8"], website="https://cedarfamily.example", website_source="email domain")

    def test_geocoding_falls_back_to_zip_and_caches(self):
        self.assertHas(self.placed["nursing_home:145001"], lat=39.801, lon=-89.641, geo_precision="address")
        self.assertHas(self.placed["nursing_home:145002"], lat=40.68, lon=-89.6, geo_precision="zip")
        self.assertHas(self.placed["nursing_home:145003"], lat=None, lon=None, geo_precision=None)
        self.assertHas(self.placed["dentist:d1"], lat=39.80, lon=-89.64, geo_precision="address")
        self.assertEqual((self.geocoder_calls, self.geocoder_calls_again), (2, 2))  # one batch per state, none the second time

    def test_websites_are_read(self):
        web = {r["id"]: r for r in pl.read_parquet(self.il.staged / "web_signals.parquet").iter_rows(named=True)}
        self.assertEqual({i.split(":")[1]: r["scrape_status"] for i, r in web.items()}, {
            "d1": "ok", "d2": "ok", "d3": "ok", "d4": "ok", "d5": "ok", "d7": "failed", "d8": "robots_blocked", "v1": "ok", "v2": "wayback", "v3": "ok"})
        self.assertHas(web["dentist:d1"], pages=3, has_privacy=True, has_about=True, has_terms=False, final_host="capitalsmiles.example",
                       home_url="https://capitalsmiles.example/")
        self.assertHas(web["veterinarian:v1"], signals=["Proudly managed by Pawsworth Vets"])
        self.assertHas(web["veterinarian:v2"], wayback="20240102030405")
        texts = dict(pl.read_parquet(self.il.staged / "web_texts.parquet").iter_rows())
        self.assertIn("[privacy] Privacy This practice is owned and operated by BrightMolar Dental Partners, LLC.", texts["dentist:d1"])
        self.assertNotIn("ignored()", texts["dentist:d1"])

    def test_website_probe(self):
        self.assertEqual(closure.probe({"tritown.example", "oldtown.example"}), {"tritown.example": ("ok", "200"), "oldtown.example": ("dns", "")})
        self.assertEqual(sorted(pl.read_parquet(paths.SHARED / "probe_cache.parquet").rows()), [("oldtown.example", "dns", ""), ("tritown.example", "ok", "200")])

    # ---- the NPI registry (four DuckDB exports and the status file) ----
    def test_npi_registry_filter(self):
        rows = {r["npi"][-1]: r for r in self.dental.iter_rows(named=True)}
        self.assertEqual(sorted(rows), ["1", "2", "3", "6", "8"])  # not: 4 deactivated, 5 not dental, 7 and 9 other states
        self.assertHas(rows["3"], entity="2", org_name='PRAIRIE "SMILES" DENTAL, LTD', address="20 SECOND ST, STE 4", zip="62702", taxonomy=fx.DENTIST, ao_title="OWNER")
        self.assertHas(rows["1"], phone="3095550140", parent_lbn="GRANDVIEW DENTAL HOLDINGS", mail_state="IL")
        self.assertHas(rows["2"], taxonomy=fx.OTHER)  # dental only by its seventh code
        self.assertHas(rows["8"], first_name="ADA", last_name="INVENTED", credential="DDS")
        self.assertEqual(self.dental_oh["npi"].to_list(), ["1000000009"])

    def test_npi_registry_side_files(self):
        def rows(name):
            return sorted(pl.read_parquet(paths.SHARED / f"nppes_il_{name}.parquet").rows())
        self.assertEqual([(r[0][-1], r[4], r[6]) for r in rows("locations")],
                         [("1", "61602", "primary"), ("2", "60601", "primary"), ("3", "62702", "primary"), ("6", "62002", "secondary"), ("8", "62702", "primary")])
        self.assertEqual(rows("othernames"), [("1000000003", "PRAIRIE KIDS SMILES", "3")])
        self.assertEqual(rows("endpoints"), [("1000000006", "DIRECT", "office@direct.gateway.example", "Y", "GATEWAY PARENT", "MO")])

    def test_npi_status_file(self):
        rows = {r["npi"][-1]: r for r in self.npi_status.iter_rows(named=True)}
        self.assertEqual(sorted(rows), ["1", "2", "3", "4", "8", "9"])
        self.assertHas(rows["4"], enumerated="05/23/2010", last_update="06/01/2020", deact_reason="OT", deact_date="01/02/2020", state="IL")
        self.assertIn(rows["1"]["deact_date"], (None, ""))
        self.assertEqual([f.name for f in (paths.RAW / "nppes").glob("npidata*")], [])  # the unpacked copy is removed

    # ---- deciding who owns what ----
    def test_ownership_of_each_place(self):
        got = {r["id"]: (r["status"], r["parent"], r["confidence"]) for r in self.second.iter_rows(named=True)}
        self.assertEqual(got, {
            "nursing_home:145001": ("corporate", "ACORN SENIOR LIVING", "high"),
            "nursing_home:145002": ("corporate", "ACORN SENIOR LIVING", "high"),
            "nursing_home:145003": ("nonprofit", None, "high"),
            "dialysis:142001": ("corporate", "Kidneyworks Inc", "high"),
            "dialysis:142002": ("independent", None, "high"),
            "hospice:141001": ("possible_pe", "QUIET HARBOR LLC", "medium"),
            "hospice:141002": ("unknown", None, "low"),
            "home_health:147001": ("corporate", "NORTHSTAR CARE INC", "high"),
            "dentist:d1": ("pe", "BrightMolar Dental Partners", "medium"),
            "dentist:d2": ("independent", None, "low"),
            "dentist:d3": ("possible_parent", "tritown.example", "medium"),
            "dentist:d4": ("possible_parent", "tritown.example", "medium"),
            "dentist:d5": ("possible_parent", "tritown.example", "medium"),
            "dentist:d6": ("possible_parent", "Grandview Dental Holdings", "medium"),
            "dentist:d7": ("unknown", None, "low"),
            "dentist:d8": ("unknown", None, "low"),
            "dentist:d10": ("independent", None, "low"),
            "veterinarian:v1": ("possible_pe", "Pawsworth Vets", "low"),  # its sponsor isn't reviewed, so never "pe"
            "veterinarian:v2": ("independent", None, "low"),
            "veterinarian:v3": ("possible_parent", "tworivers.example", "low"),  # shared with a place in Ohio
        })

    def test_classifying_twice_changes_nothing(self):
        self.assertEqual(self.first.sort("id").to_dicts(), self.second.select(self.first.columns).sort("id").to_dicts())
        self.assertEqual(pl.read_parquet(self.il.staged / "excluded.parquet").select("id", "excluded_reason").rows(),
                         [("dentist:d9", "name says it is not a clinic")])

    # ---- the files the site reads ----
    def test_facility_files(self):
        self.assertEqual(sorted(f.name for f in (self.out / "z3").glob("*.json")), ["432.json", "616.json", "627.json"])
        self.assertEqual(len(self.facilities), 21)
        self.assertHas(self.facilities["dentist:d1"], status="pe", parent="BrightMolar Dental Partners", pe_sponsor="Example Sponsor One",
                       parent_e="brightmolar-dental-partners", lat=39.8, lon=-89.64, zip="62701", z3="627", owners=[])
        self.assertHas(self.facilities["dentist:d3"], status="local_group")  # three offices, one city
        self.assertIn("are all in Peoria", self.facilities["dentist:d3"]["evidence"])
        self.assertHas(self.facilities["veterinarian:v3"], status="possible_parent")  # two states apart: not a local group
        self.assertHas(self.facilities["dentist:d7"], closure_note="Its website (oldtown.example) no longer exists.")
        self.assertTrue(self.facilities["dentist:d10"]["closure_note"].startswith(
            "Listed under Ada Invented, whose Illinois license is not renewed (expired September 2021)."))
        self.assertHas(self.facilities["nursing_home:145001"], owners=[
            {"n": "Acorn Holdings LLC", "e": "acorn", "role": "owner", "pct": 100.0, "since": "01/01/2010", "via": True}])

    def test_overview_and_zip_centers(self):
        overview = self.read("overview.json")
        self.assertEqual(overview["432"], {"lat": 39.9605, "lon": -83.0005, "b": [-83.001, 39.96, -83.0, 39.961],
                                           "n": [["nursing_home", "nonprofit", 0, "OH", 1], ["veterinarian", "possible_parent", 0, "OH", 1]]})
        self.assertEqual(sum(n[-1] for z in overview.values() for n in z["n"]), 21)
        self.assertIn(["dentist", "local_group", 0, "IL", 3], overview["616"]["n"])
        self.assertEqual(self.read("zips.json"), {"62701": [39.8, -89.65], "62702": [39.82, -89.64], "61602": [40.68, -89.6], "43215": [39.96, -83.01]})

    def test_owner_file(self):
        owners = self.read("owners.json")
        self.assertHas(owners["acorn-senior-living"], name="Acorn Senior Living", kind="chain", total=2, national=40, statuses={"corporate": 2}, children=["acorn"])
        self.assertHas(owners["acorn"], parent="acorn-senior-living", flags=["holding_company"], nat={"nursing_home": 1})
        self.assertHas(owners["northstar-care"], nat={"home_health": 3}, total=1)
        self.assertHas(owners["brightmolar-dental-partners"], sponsor={"name": "Example Sponsor One", "reviewed": True})
        self.assertHas(owners["pawsworth-vets"], sponsor={"name": "Example Sponsor Two", "reviewed": False})
        self.assertHas(owners["tworivers-example"], total=2, facs=[
            ["veterinarian:v3", "Two Rivers Pet Clinic", "veterinarian", "Peoria", "possible_parent", 40.74, -89.56, "616"],
            ["veterinarian:o1", "Two Rivers Pet Clinic Columbus", "veterinarian", "Columbus", "possible_parent", 39.96, -83.0, "432"]])
        self.assertNotIn("INVENTED, PERSON", json.dumps(owners).upper())
        self.assertNotIn("PERSON, INVENTED", json.dumps([owners, self.facilities]).upper())  # people who own a share are never published

    def test_meta_file(self):
        meta = self.read("meta.json")
        self.assertHas(meta, unplaced=1, possibly_closed=2, excluded={"name says it is not a clinic": 1}, bounds=[[39.78, -89.68], [40.74, -83.0]])
        self.assertEqual([r["id"] for r in meta["regions"]], ["il", "oh"])
        counts = {i["id"]: {k: n for k, n in i["counts"].items() if n} for i in meta["industries"] if "counts" in i}
        self.assertEqual(counts, {
            "nursing_home": {"corporate": 2, "nonprofit": 2}, "dialysis": {"corporate": 1, "independent": 1}, "hospice": {"possible_pe": 1, "unknown": 1},
            "home_health": {"corporate": 1}, "dentist": {"pe": 1, "possible_parent": 1, "local_group": 3, "independent": 2, "unknown": 2},
            "veterinarian": {"possible_pe": 1, "possible_parent": 2, "independent": 1}})

    def test_dates_behind_every_entry(self):
        dates = self.read("meta.json")["dates"]
        today = datetime.date.today().isoformat()
        self.assertEqual(dates["sources"]["overture"], {"as_of": fx.RELEASE[:10], "copied": {"IL": today, "OH": today}})
        self.assertEqual(dates["sources"]["owners_hospice"], {"as_of": None, "copied": {"US": today}})  # a new copy drops the old file's date
        self.assertEqual(dates["sources"]["cms_nursing_home"], {"as_of": None, "copied": {"IL": today, "OH": today}})  # the made-up rows carry none
        self.assertEqual(dates["sources"]["npi"], {"as_of": "2026-09-13", "copied": {"US": today}})
        self.assertEqual(dates["archived"], {"veterinarian:v2": "2024-01-02"})
        self.assertEqual(self.facilities["dentist:d1"]["read_on"], today)
        self.assertNotIn("read_on", self.facilities["nursing_home:145001"])
        chains = {c["name"]: c["reviewed"] for c in dates["chains"].values()}
        self.assertEqual(set(chains), {f["parent"] for f in fx.FIRMS})
        self.assertEqual(chains["BrightMolar Dental Partners"], "2026-01-01")  # listed twice: the reviewed entry comes first
        self.assertIsNone(chains["Pawsworth Vets"])

    def test_dates_step_changes_only_the_dates(self):
        path = self.out / "meta.json"
        before = path.read_text()
        self.addCleanup(path.write_text, before)
        old = json.loads(before)
        del old["dates"]
        path.write_text(json.dumps(old))
        with self.assertRaises(SystemExit):  # push refuses data without dates
            storage.dates_gate()
        self.pipeline("dates")
        storage.dates_gate()
        self.assertEqual(json.loads(path.read_text()), json.loads(before))

    def test_site_copy_is_ready_to_publish(self):
        site = storage.stamped_web()
        self.addCleanup(shutil.rmtree, site)
        self.assertIn(f"<lastmod>{self.read('meta.json')['built']}</lastmod>", (site / "sitemap.xml").read_text())
        self.assertRegex((site / "index.html").read_text(), r'"app\.js\?v=[0-9a-f]{12}"')


if __name__ == "__main__":
    unittest.main()
