"""The made-up world tests/test_smoke.py runs the pipeline on. Every business, company, person, address and website
here is invented (websites use the reserved .example ending). Nothing is fetched from the internet: `World` answers the
pipeline's web requests from a small server on this computer, so the real httpx client still does the talking.
"""

import csv
import io
import json
import struct
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlparse

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

RELEASE = "2026-01-01.0"
STAMP = "20050523-20260913"  # the NPPES file names nppes.py expects

# Replaces the real chain list, so editing config/pe_firms.yaml can't break these tests.
FIRMS = [
    {"match": "brightmolar", "parent": "BrightMolar Dental Partners", "sponsor": "Example Sponsor One", "reviewed": True,
     "review": {"verdict": "pe", "date": "2026-01-01", "summary": "Invented.", "sources": []}},
    {"match": "pawsworth", "parent": "Pawsworth Vets", "sponsor": "Example Sponsor Two", "reviewed": False},
    {"match": "bright molar", "parent": "BrightMolar Dental Partners"},  # the same chain again, as config/pe_firms.yaml does
]

# ---- CMS provider data (nursing homes, dialysis, hospice, home health) ----


def _nursing(ccn, name, address, city, state, zip_, ownership, chain, beds, rating):
    return {"cms_certification_number_ccn": ccn, "provider_name": name, "provider_address": address, "citytown": city, "state": state,
            "zip_code": zip_, "telephone_number": "5550100", "ownership_type": ownership, "number_of_certified_beds": beds,
            "overall_rating": rating, "chain_name": chain, "number_of_facilities_in_chain": "40" if chain else "",
            "provider_changed_ownership_in_last_12_months": "N"}


def _owner(ccn, state, kind, name, pct):
    return {"cms_certification_number_ccn": ccn, "state": state, "owner_type": kind, "owner_name": name, "ownership_percentage": pct,
            "role_played_by_owner_or_manager_in_facility": "5% OR GREATER DIRECT OWNERSHIP INTEREST", "association_date": "since 01/01/2010"}


def _facility(ccn, name, address, city, state, zip_, **kw):
    return {"cms_certification_number_ccn": ccn, "facility_name": name, "provider_name": name, "address_line_1": address, "address": address,
            "citytown": city, "state": state, "zip_code": zip_, "telephone_number": "5550101", **kw}


CMS = {
    "4pq5-n9py": [  # nursing homes: three in Illinois, so the two-row pages of the test need a second request
        _nursing("145001", "MAPLE GROVE NURSING", "1 MAPLE ST", "SPRINGFIELD", "IL", "62701", "For profit - LLC", "ACORN SENIOR LIVING", "120", "4"),
        _nursing("145002", "RIVER BEND CARE", "2 RIVER RD", "PEORIA", "IL", "61602", "For profit - LLC", "ACORN SENIOR LIVING", "80", ""),
        _nursing("145003", "SAINT EXAMPLE HOME", "3 NOWHERE LN", "NOWHERE", "IL", "62999", "Non profit - Corporation", "", "50", "5"),
        _nursing("365001", "BUCKEYE NURSING", "4 HIGH ST", "COLUMBUS", "OH", "43215", "Government - County", "", "60", "3"),
    ],
    "y2hd-n93e": [
        _owner("145001", "IL", "Organization", "ACORN HOLDINGS LLC", "100%"),
        _owner("145001", "IL", "Individual", "PERSON, INVENTED", "50%"),  # must never reach the output
        _owner("145002", "IL", "Organization", "ACORN HOLDINGS LLC", "NOT APPLICABLE"),
    ],
    "23ew-n7w9": [
        _facility("142001", "KIDNEYWORKS SPRINGFIELD", "5 ELM ST", "SPRINGFIELD", "IL", "62701", chain_organization="Kidneyworks Inc",
                  profit_or_nonprofit="Profit", of_dialysis_stations="12", five_star="5"),
        _facility("142002", "LONE DIALYSIS", "6 OAK ST", "SPRINGFIELD", "IL", "62702", chain_organization="Independent",
                  profit_or_nonprofit="Profit", of_dialysis_stations="8", five_star="Not Available"),
    ],
    "yc9t-dgbk": [
        _facility("141001", "QUIET HOSPICE", "7 PINE ST", "SPRINGFIELD", "IL", "62701", ownership_type="For-Profit"),
        _facility("141002", "UNLISTED HOSPICE", "8 PINE ST", "SPRINGFIELD", "IL", "62701", ownership_type="For-Profit"),
    ],
    "6jpm-sxkc": [
        _facility("147001", "NORTHSTAR HOME HEALTH", "9 ASH ST", "PEORIA", "IL", "61602", type_of_ownership="PROPRIETARY",
                  quality_of_patient_care_star_rating="3.5"),
    ],
}

# ---- PECOS owner records: dataset id -> rows ----


def _pecos(enrollment, name, pct="100", kind="O", **flags):
    return {"ENROLLMENT ID": enrollment, "TYPE - OWNER": kind, "ORGANIZATION NAME - OWNER": name, "PERCENTAGE OWNERSHIP": pct,
            "ROLE TEXT - OWNER": "5% OR GREATER DIRECT OWNERSHIP INTEREST", "ASSOCIATION DATE - OWNER": "2010-01-01",
            "OWNED BY ANOTHER ORG OR IND - OWNER": "N", **flags}


PECOS = {
    "e983965e-1603-4cb8-82b5-c40090e380d1": [_pecos("H1", "QUIET HARBOR LLC", "62.5", **{"PRIVATE EQUITY COMPANY - OWNER": "Y"})],
    "25704213-e833-4b8b-9dbc-58dd17149209": [{"ENROLLMENT ID": "H1", "CCN": "141001"}],
    "fc009b2d-7846-44b1-b4a1-692f0c143879": [  # one owner, three agencies nationwide, one of them in Illinois
        _pecos("A1", "NORTHSTAR CARE INC"), _pecos("A2", "NORTHSTAR CARE, INC."), _pecos("A3", "NORTHSTAR CARE INC"), _pecos("A1", "", "0", kind="I")],
    "15f64ab4-3172-4a27-b589-ebd67a6d28aa": [{"ENROLLMENT ID": "A1", "CCN": "147001"}, {"ENROLLMENT ID": "A2", "CCN": ""}],
    "afe44b85-cc6d-40d7-b5df-00ae8910d1d2": [_pecos("N1", "ACORN HOLDINGS LLC", **{"HOLDING COMPANY - OWNER": "Y"})],
    "5f2c306f-3b1c-42cd-b037-187b2ce22126": [{"ENROLLMENT ID": "N1", "CCN": "145001"}],
}

# ---- Overture places ----


def _place(id_, name, category, address, city, state, zip_, lat, lon, website=None, phone=None, email=None, brand=None,
           alternates=None, status="open"):
    return {
        "id": id_, "names": {"primary": name}, "taxonomy": {"primary": category, "alternates": alternates},
        "websites": [website] if website else None, "phones": [phone] if phone else None, "emails": [email] if email else None,
        "addresses": [{"freeform": address, "locality": city, "postcode": zip_, "region": state, "country": "US"}],
        "bbox": {"xmin": lon, "xmax": lon, "ymin": lat, "ymax": lat}, "geometry": struct.pack("<BIdd", 1, 1, lon, lat),
        "confidence": 0.9, "brand": {"names": {"primary": brand}} if brand else None, "operating_status": status,
    }


TRI, TWO = "https://tritown.example/", "https://tworivers.example/"
PLACES = [
    _place("d1", "Capital Smiles", "dental_clinic", "10 First St", "Springfield", "IL", "62701-1234", 39.80, -89.64, "https://capitalsmiles.example/", "+12175550110"),
    _place("d2", "Prairie Smiles Dental", "general_dentistry", "20 Second Street", "Springfield", "IL", "62702", 39.82, -89.65, "https://prairiesmiles.example/"),
    _place("d3", "Tri Town Dental East", "dental_clinic", "30 Third St", "Peoria", "IL", "61602", 40.69, -89.59, TRI),
    _place("d4", "Tri Town Dental West", "dental_clinic", "31 Third St", "Peoria", "IL", "61602", 40.70, -89.60, TRI),
    _place("d5", "Tri Town Dental North", "orthodontics", "32 Third St", "Peoria", "IL", "61602", 40.71, -89.61, TRI),
    _place("d6", "Lakeview Dentistry", "dental_clinic", "40 Lake Ave", "Peoria", "IL", "61602", 40.72, -89.58, phone="(309) 555-0140"),
    _place("d7", "Old Town Dental", "dental_clinic", "50 Old Rd", "Springfield", "IL", "62701", 39.79, -89.63, "https://oldtown.example/"),
    # filed under a generic category, no status: kept because the name says dentistry; its website comes from its email
    _place("d8", "Cedar Family Dentistry", "health_care", "60 Cedar Rd", "Springfield", "IL", "62702", 39.83, -89.66, email="office@cedarfamily.example", status=None),
    _place("d9", "Molarworks Dental Lab", "dental_clinic", "70 Lab Rd", "Springfield", "IL", "62702", 39.84, -89.67),  # removed later: not a clinic
    _place("d10", "Dr. Ada Invented, DDS", "dental_clinic", "80 Quiet St", "Springfield", "IL", "62702", 39.85, -89.68),
    _place("v1", "Happy Tails Animal Hospital", "animal_hospital", "90 Tail Ln", "Springfield", "IL", "62701", 39.78, -89.62, "https://happytails.example/"),
    _place("v2", "Riverside Veterinary Clinic", "pet_groomer", "91 Bank St", "Peoria", "IL", "61602", 40.73, -89.57, "https://riversidevet.example/"),
    _place("v3", "Two Rivers Pet Clinic", "veterinarian", "92 Dock St", "Peoria", "IL", "61602", 40.74, -89.56, TWO),
    _place("o1", "Two Rivers Pet Clinic Columbus", "veterinarian", "93 High St", "Columbus", "OH", "43215", 39.96, -83.00, TWO),
    # each of these breaks one condition of the query, so none may appear
    _place("x1", "Across the River Dental", "dental_clinic", "1 X St", "St. Louis", "MO", "63101", 38.63, -90.20),
    _place("x2", "Mislocated Dental", "dental_clinic", "2 X St", "Springfield", "IL", "62701", 45.00, -89.00),
    _place("x3", "Shut Dental", "dental_clinic", "3 X St", "Springfield", "IL", "62701", 39.80, -89.60, status="permanently_closed"),
    _place("x4", "Statewide Dental Laboratory", "health_care", "4 X St", "Springfield", "IL", "62701", 39.80, -89.60),
    _place("x5", "Corner Health", "health_care", "5 X St", "Springfield", "IL", "62701", 39.80, -89.60),
    _place("x6", "Dental Themed Cafe", "restaurant", "6 X St", "Springfield", "IL", "62701", 39.80, -89.60),
]


def write_places(folder) -> None:
    """GeoParquet laid out as Overture publishes it, written without DuckDB (the thing being tested)."""
    f32, s = pa.float32(), pa.string()
    schema = pa.schema([
        ("id", s), ("names", pa.struct([("primary", s)])), ("taxonomy", pa.struct([("primary", s), ("alternates", pa.list_(s))])),
        ("websites", pa.list_(s)), ("phones", pa.list_(s)), ("emails", pa.list_(s)),
        ("addresses", pa.list_(pa.struct([(k, s) for k in ("freeform", "locality", "postcode", "region", "country")]))),
        ("bbox", pa.struct([(k, f32) for k in ("xmin", "xmax", "ymin", "ymax")])), ("geometry", pa.binary()), ("confidence", pa.float64()),
        ("brand", pa.struct([("names", pa.struct([("primary", s)]))])), ("operating_status", s),
    ], metadata={"geo": json.dumps({"version": "1.1.0", "primary_column": "geometry", "columns": {"geometry": {"encoding": "WKB", "geometry_types": ["Point"]}}})})
    d = folder / RELEASE / "theme=places" / "type=place"
    d.mkdir(parents=True)
    half = len(PLACES) // 2
    for i, part in enumerate((PLACES[:half], PLACES[half:])):  # more than one file, as in the real release
        pq.write_table(pa.Table.from_pylist(part, schema=schema), d / f"part-{i}.parquet")


# ---- NPPES, the NPI registry (dentists) ----
_LOC, _SEC = "Provider Business Practice Location Address", "Provider Secondary Practice Location Address"
_MAIN = {
    "npi": "NPI", "entity": "Entity Type Code", "org": "Provider Organization Name (Legal Business Name)", "last": "Provider Last Name (Legal Name)",
    "first": "Provider First Name", "cred": "Provider Credential Text", "dba": "Provider Other Organization Name",
    "mail": "Provider First Line Business Mailing Address", "mail_city": "Provider Business Mailing Address City Name",
    "mail_state": "Provider Business Mailing Address State Name", "address": "Provider First Line Business Practice Location Address",
    "city": f"{_LOC} City Name", "state": f"{_LOC} State Name", "zip": f"{_LOC} Postal Code", "phone": f"{_LOC} Telephone Number",
    "enumerated": "Provider Enumeration Date", "updated": "Last Update Date", "deact_reason": "NPI Deactivation Reason Code",
    "deact": "NPI Deactivation Date", "react": "NPI Reactivation Date", "ao_last": "Authorized Official Last Name",
    "ao_first": "Authorized Official First Name", "ao_title": "Authorized Official Title or Position", "ao_phone": "Authorized Official Telephone Number",
    **{f"tax{i}": f"Healthcare Provider Taxonomy Code_{i}" for i in range(1, 16)},
    "subpart": "Is Organization Subpart", "parent": "Parent Organization LBN", "parent_tin": "Parent Organization TIN",
}
DENTIST, DENTAL_CENTER, OTHER = "122300000X", "261QD0000X", "207Q00000X"


def _npi(n, **kw):
    return {"npi": f"100000000{n}", "entity": "2", "mail_state": kw.get("state", "IL"), "mail_city": "SOMEWHERE", "enumerated": "05/23/2010",
            "updated": "06/01/2020", "ao_title": "OWNER", "ao_last": f"SIGNER{n}", "ao_first": "INVENTED", "state": "IL", **kw}


NPPES = [
    _npi(1, org="LAKEVIEW DENTISTRY PC", address="PO BOX 1", city="PEORIA", zip="616021234", phone="3095550140", tax1=DENTIST, parent="GRANDVIEW DENTAL HOLDINGS"),
    _npi(2, org="HILLTOP DENTAL", address="1 HILL ST", city="CHICAGO", zip="60601", tax1=OTHER, tax7=DENTAL_CENTER, parent="GRANDVIEW DENTAL HOLDINGS"),
    _npi(3, org='PRAIRIE "SMILES" DENTAL, LTD', address="20 SECOND ST, STE 4", city="SPRINGFIELD", zip="627020001", tax1=DENTIST),
    _npi(4, org="GONE DENTAL", address="4 PAST ST", city="PEORIA", zip="61602", tax1=DENTIST, deact="01/02/2020", deact_reason="OT"),
    _npi(5, org="EYE DOCTORS", address="5 EYE ST", city="PEORIA", zip="61602", tax1=OTHER),
    _npi(6, org="GATEWAY DENTAL GROUP", address="6 ARCH ST", city="ST LOUIS", state="MO", zip="63101", tax1=DENTIST),  # has an Illinois branch
    _npi(7, org="MISSOURI ONLY DENTAL", address="7 ARCH ST", city="ST LOUIS", state="MO", zip="63101", tax1=DENTIST),
    _npi(8, entity="1", first="ADA", last="INVENTED", cred="DDS", address="80 QUIET ST", city="SPRINGFIELD", zip="62702", tax1=DENTIST, ao_last="", ao_first="", ao_title=""),
    _npi(9, org="BUCKEYE DENTAL", address="9 HIGH ST", city="COLUMBUS", state="OH", zip="43215", tax1=DENTIST),
]


def _csv(path, header, rows) -> None:
    with open(path, "w", newline="") as f:  # every field quoted, as CMS publishes them
        w = csv.DictWriter(f, header, restval="", quoting=csv.QUOTE_ALL)
        w.writeheader()
        w.writerows(rows)


def write_nppes(folder) -> None:
    folder.mkdir(parents=True)
    _csv(folder / f"npidata_pfile_{STAMP}.csv", list(_MAIN.values()), [{_MAIN[k]: v for k, v in r.items()} for r in NPPES])
    pl_cols = ["NPI", f"{_SEC}- Address Line 1", f"{_SEC} - City Name", f"{_SEC} - State Name", f"{_SEC} - Postal Code", f"{_SEC} - Telephone Number"]
    _csv(folder / f"pl_pfile_{STAMP}.csv", pl_cols, [dict(zip(pl_cols, r)) for r in [
        ("1000000006", "66 BRANCH ST", "ALTON", "IL", "620021111", "6185550166"),
        ("1000000007", "77 BRANCH ST", "KANSAS CITY", "MO", "64101", ""),
        ("1000000005", "55 EYE ST", "ALTON", "IL", "62002", ""),  # in Illinois, but not dental
    ]])
    names = ["NPI", "Provider Other Organization Name", "Provider Other Organization Name Type Code", "Created Date"]
    _csv(folder / f"othername_pfile_{STAMP}.csv", names, [dict(zip(names, r)) for r in [
        ("1000000003", "PRAIRIE KIDS SMILES", "3", "01/01/2020"), ("1000000007", "NOT WANTED", "3", "01/01/2020")]])
    ends = ["NPI", "Endpoint Type", "Endpoint", "Affiliation", "Affiliation Legal Business Name", "Affiliation Address State"]
    _csv(folder / f"endpoint_pfile_{STAMP}.csv", ends, [dict(zip(ends, r)) for r in [
        ("1000000006", "DIRECT", "office@direct.gateway.example", "Y", "GATEWAY PARENT", "MO"), ("1000000005", "DIRECT", "x@y.example", "N", "", "")]])


def zip_nppes(folder) -> None:
    """Pack the main file into the monthly archive and remove it, which is how build_status() finds it."""
    f = folder / f"npidata_pfile_{STAMP}.csv"
    with zipfile.ZipFile(folder / "NPPES_Test.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(f, f.name)
    f.unlink()


# ---- everything else on the web ----
LICENSES = [{"first_name": "Ada", "last_name": "Invented", "state": "IL", "zip": "62702", "city": "Springfield", "license_status": "NOT RENEWED",
             "expiration_date": "09/30/2021", "license_number": "1", "description": "LICENSED DENTIST"}]
CENTROIDS = {"62701": (39.8, -89.65), "62702": (39.82, -89.64), "61602": (40.68, -89.6), "43215": (39.96, -83.01), "90001": (33.97, -118.25)}
STREETS = {"1 Maple St": (39.801, -89.641), "5 Elm St": (39.802, -89.642), "6 Oak St": (39.803, -89.643), "7 Pine St": (39.804, -89.644),
           "8 Pine St": (39.805, -89.645), "9 Ash St": (40.691, -89.591), "4 High St": (39.961, -83.001)}  # 2 River Rd and 3 Nowhere Ln don't match
WELCOME = "New patients welcome, call us for an appointment. " * 8
SITES = {
    "capitalsmiles.example": {
        "/": f'<title>Capital Smiles</title><p>{WELCOME}</p><script>ignored()</script><a href="/privacy">Privacy Policy</a> <a href="/about">About us</a>',
        "/privacy": "<h1>Privacy</h1><p>This practice is owned and operated by BrightMolar Dental Partners, LLC.</p>",
        "/about": "<h1>About our team</h1><p>We like teeth.</p>"},
    "prairiesmiles.example": {"/": f"<p>{WELCOME}</p>", "/about-us": "<h1>About us</h1><p>One office since 1990.</p>"},
    "tritown.example": {"/": f"<p>{WELCOME}</p>"},
    "tworivers.example": {"/": f"<p>{WELCOME}</p>"},
    "happytails.example": {"/": f"<p>{WELCOME}</p><p>Proudly managed by Pawsworth Vets</p>"},
    "cedarfamily.example": {"/robots.txt": "User-agent: *\nDisallow: /", "/": "never fetched"},
}
DEAD = {"oldtown.example", "riversidevet.example"}  # no such domain any more
ARCHIVED = {"https://riversidevet.example/": f"<p>{WELCOME}</p>"}  # but the Internet Archive kept this one


class World:
    """Answers the pipeline's requests. `calls` lists (method, host, path); `unexpected` anything it had no answer for."""

    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []
        self.unexpected: list[str] = []
        world = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self._answer(b"")

            def do_POST(self):
                self._answer(self.rfile.read(int(self.headers["Content-Length"])))

            def _answer(self, body):
                host = self.headers["Host"].split(":")[0]
                world.calls.append((self.command, host, self.path))
                status, kind, out, extra = world.answer(host, self.path, body, self.headers)
                self.send_response(status)
                for k, v in {"Content-Type": kind, "Content-Length": str(len(out)), **extra}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def transport(self, real):
        """A stand-in for httpx.HTTPTransport.handle_request that sends every request to this server instead."""

        def handle_request(transport, request):
            if request.url.host in DEAD:
                raise httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known", request=request)
            return real(transport, httpx.Request(request.method, request.url.copy_with(scheme="http", host="127.0.0.1", port=self.port),
                                                 headers=request.headers, stream=request.stream, extensions=request.extensions))
        return handle_request

    def answer(self, host, path, body, headers):
        u = urlparse(path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}

        def reply(data, kind="application/json", status=200, **extra):
            return status, kind, data if isinstance(data, bytes) else data.encode() if isinstance(data, str) else json.dumps(data).encode(), extra

        def page(rows, limit, offset):
            return reply(rows[int(offset): int(offset) + int(limit)])

        if host == "data.cms.gov" and u.path.startswith("/provider-data/"):
            want = json.loads(body)
            rows = [r for r in CMS[u.path.split("/")[-2]] if r["state"] == want["conditions"][0]["value"]]
            return reply({"results": rows[want["offset"]: want["offset"] + want["limit"]]})
        if host == "data.cms.gov":
            return page(PECOS[u.path.split("/")[-2]], q["size"], q["offset"])
        if host == "stac.overturemaps.org":
            return reply({"latest": RELEASE})
        if host == "data.illinois.gov":
            return page(LICENSES, q["$limit"], q["$offset"])
        if host == "www2.census.gov":
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:  # the real file pads its last column with spaces
                z.writestr("zcta.txt", "GEOID\tALAND\tINTPTLAT\tINTPTLONG   \n" + "".join(f"{k}\t1\t{la}\t{lo}   \n" for k, (la, lo) in CENTROIDS.items()))
            return reply(buf.getvalue(), "application/zip")
        if host == "geocoding.geo.census.gov":  # a CSV file in a multipart form, answered with a CSV
            assert "multipart/form-data" in headers["Content-Type"] and b"Public_AR_Current" in body
            sent = body.decode().split("text/csv\r\n\r\n")[1].split("\r\n--")[0]
            out = io.StringIO()
            for i, street, city, state, zip_ in csv.reader(io.StringIO(sent)):
                hit = STREETS.get(street)
                full = f"{street}, {city}, {state}, {zip_}"
                csv.writer(out).writerow([i, full, "Match", "Exact", full.upper(), f"{hit[1]},{hit[0]}", "1", "L"] if hit else [i, full, "No_Match"])
            return reply(out.getvalue(), "text/csv")
        if host == "web.archive.org":
            stamp, _, url = u.path.removeprefix("/web/").partition("id_/")
            if url not in ARCHIVED:
                return reply("not archived", "text/html", 404)
            if stamp == "2":  # the archive redirects to the nearest snapshot
                return reply("", "text/html", 302, Location=f"https://web.archive.org/web/20240102030405id_/{url}")
            return reply(ARCHIVED[url], "text/html")
        if host in SITES:
            html = SITES[host].get(u.path)
            return reply(html or "not found", "text/html; charset=utf-8", 200 if html else 404)
        self.unexpected.append(f"{host}{path}")
        return reply("unexpected request", "text/plain", 500)
