"""NPPES (the NPI registry) for Illinois dental practices.

Filters the monthly full file (download.cms.gov/nppes, ~12 GB unpacked) to Illinois dental
records once, keeps the slim result as Parquet, and joins it to our dentist places by phone and
address. What it adds, with no website needed: the practice's NPI, its legal / DBA name, the
*authorized official* who signed its enrollment, the mailing address (often a corporate office,
possibly out of state) and the parent organization, so groups show up as many practices sharing
one official, mailing address or parent.

Veterinarians are not covered: NPPES enumerates human health care providers.
"""

import hashlib
import re

import duckdb
import polars as pl

from . import dates, paths
from .region import Region

CSV = "npidata_pfile_20050523-20260913.csv"
DENTAL_TAXONOMY = r"^(122|261QD)"  # dentists and specialists (122...), dental clinics/centers (261QD...)


def build_il(region: Region, force: bool = False):
    """Filter the archive to dental NPIs that practice in `region`: primary location there, or a secondary
    location there (a group's out-of-state head office with Illinois branches is exactly what we want).
    Writes the NPI table plus locations, DBA names and endpoints for those NPIs."""
    shared = paths.ensure(paths.SHARED)
    out = shared / f"nppes_{region.id}_dental.parquet"
    if out.exists() and not force:
        return pl.read_parquet(out)
    d = paths.RAW / "nppes"
    stamp = "20050523-20260913"
    con = duckdb.connect()
    tax = " or ".join(f'regexp_matches("Healthcare Provider Taxonomy Code_{i}", \'{DENTAL_TAXONOMY}\')' for i in range(1, 16))
    con.execute(f"""create temp table sec as select "NPI" as npi, "Provider Secondary Practice Location Address- Address Line 1" as address,
        "Provider Secondary Practice Location Address - City Name" as city, "Provider Secondary Practice Location Address - State Name" as state,
        left("Provider Secondary Practice Location Address - Postal Code", 5) as zip,
        "Provider Secondary Practice Location Address - Telephone Number" as phone
        from read_csv('{d / f"pl_pfile_{stamp}.csv"}', header=true, all_varchar=true, ignore_errors=true)
        where "Provider Secondary Practice Location Address - State Name" = '{region.state}'""")
    con.execute(f"""
        copy (
          select "NPI" as npi, "Entity Type Code" as entity,
                 "Provider Organization Name (Legal Business Name)" as org_name,
                 "Provider Other Organization Name" as dba,
                 "Provider First Name" as first_name, "Provider Last Name (Legal Name)" as last_name,
                 "Provider Credential Text" as credential,
                 "Provider First Line Business Practice Location Address" as address,
                 "Provider Business Practice Location Address City Name" as city,
                 "Provider Business Practice Location Address State Name" as state,
                 left("Provider Business Practice Location Address Postal Code", 5) as zip,
                 "Provider Business Practice Location Address Telephone Number" as phone,
                 "Provider First Line Business Mailing Address" as mail_address,
                 "Provider Business Mailing Address City Name" as mail_city,
                 "Provider Business Mailing Address State Name" as mail_state,
                 "Authorized Official Last Name" as ao_last, "Authorized Official First Name" as ao_first,
                 "Authorized Official Title or Position" as ao_title, "Authorized Official Telephone Number" as ao_phone,
                 "Is Organization Subpart" as subpart, "Parent Organization LBN" as parent_lbn,
                 "Parent Organization TIN" as parent_tin, "Healthcare Provider Taxonomy Code_1" as taxonomy
          from read_csv('{d / f"npidata_pfile_{stamp}.csv"}', header=true, all_varchar=true, ignore_errors=true)
          where ("NPI Deactivation Date" is null or "NPI Deactivation Date" = '')
            and ({tax})
            and ("Provider Business Practice Location Address State Name" = '{region.state}' or "NPI" in (select npi from sec))
        ) to '{out}' (format parquet, compression zstd)
    """)
    con.execute(f"create temp table main as select * from read_parquet('{out}')")
    # every Illinois location of those NPIs: the primary one plus secondary ones
    con.execute(f"""copy (
        select npi, address, city, state, zip, phone, 'primary' as kind from main where state = '{region.state}'
        union all select npi, address, city, state, zip, phone, 'secondary' from sec where npi in (select npi from main)
      ) to '{shared / f"nppes_{region.id}_locations.parquet"}' (format parquet)""")
    con.execute(f"""copy (
        select "NPI" as npi, "Provider Other Organization Name" as name, "Provider Other Organization Name Type Code" as type_code
        from read_csv('{d / f"othername_pfile_{stamp}.csv"}', header=true, all_varchar=true, ignore_errors=true)
        where "NPI" in (select npi from main)
      ) to '{shared / f"nppes_{region.id}_othernames.parquet"}' (format parquet)""")
    con.execute(f"""copy (
        select "NPI" as npi, "Endpoint Type" as type, "Endpoint" as endpoint, "Affiliation" as affiliated,
               "Affiliation Legal Business Name" as affiliation_lbn, "Affiliation Address State" as affiliation_state
        from read_csv('{d / f"endpoint_pfile_{stamp}.csv"}', header=true, all_varchar=true, ignore_errors=true)
        where "NPI" in (select npi from main)
      ) to '{shared / f"nppes_{region.id}_endpoints.parquet"}' (format parquet)""")
    end = stamp.split("-")[1]  # the file name says which day the registry was exported
    dates.record("npi", "US", f"{end[:4]}-{end[4:6]}-{end[6:]}")
    return pl.read_parquet(out)


def digits(s: str | None, n: int = 10) -> str:
    return re.sub(r"\D", "", s or "")[-n:]


def street_key(address: str, zip_: str) -> str:
    a = re.sub(r"\b(suite|ste|unit|apt|floor|fl|#)\b.*$", "", (address or "").lower())
    a = re.sub(r"\b(street|st)\b", "st", a)
    a = re.sub(r"\b(avenue|ave)\b", "ave", a)
    a = re.sub(r"\b(road|rd)\b", "rd", a)
    a = re.sub(r"\b(drive|dr)\b", "dr", a)
    a = re.sub(r"\b(boulevard|blvd)\b", "blvd", a)
    a = re.sub(r"\b(north|n)\b", "n", a); a = re.sub(r"\b(south|s)\b", "s", a)
    a = re.sub(r"\b(east|e)\b", "e", a); a = re.sub(r"\b(west|w)\b", "w", a)
    return re.sub(r"[^a-z0-9]", "", a) + (zip_ or "")[:5]


GENERIC = {"dental", "dentistry", "dentist", "dds", "dmd", "pc", "ltd", "llc", "inc", "the", "of", "and", "family", "care", "center", "centre",
           "associates", "group", "clinic", "office", "dr", "orthodontics", "orthodontic", "oral", "surgery", "implant", "implants"}


def _toks(s: str | None) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if t not in GENERIC and len(t) > 2}


def match_places(places: pl.DataFrame, n: pl.DataFrame, region_id: str = "il") -> dict[str, dict]:
    """place id -> registry facts. Organizations match by phone or street address across ALL their Illinois
    locations (primary and secondary), and by legal name, DBA and other names; the best name overlap wins.
    A place with no organization record can still match a solo practitioner."""
    shared = paths.SHARED
    loc = pl.read_parquet(shared / f"nppes_{region_id}_locations.parquet") if (shared / f"nppes_{region_id}_locations.parquet").exists() else None
    other = pl.read_parquet(shared / f"nppes_{region_id}_othernames.parquet") if (shared / f"nppes_{region_id}_othernames.parquet").exists() else None
    ends = pl.read_parquet(shared / f"nppes_{region_id}_endpoints.parquet") if (shared / f"nppes_{region_id}_endpoints.parquet").exists() else None

    rows = {r["npi"]: r for r in n.to_dicts()}
    aliases: dict[str, set[str]] = {}
    for npi, name, _ in (other.iter_rows() if other is not None else []):
        aliases.setdefault(npi, set()).update(_toks(name))
    by_phone, by_addr, il_locs = {}, {}, {}
    for npi, address, city, state, zip_, phone, kind in (loc.iter_rows() if loc is not None else []):
        r = rows.get(npi)
        if not r:
            continue
        il_locs.setdefault(npi, set()).add(street_key(address or "", zip_ or ""))
        if digits(phone):
            by_phone.setdefault(digits(phone), {})[npi] = r
        by_addr.setdefault(street_key(address or "", zip_ or ""), {})[npi] = r
    if loc is None:  # older runs: primary location only
        for r in rows.values():
            if digits(r["phone"]):
                by_phone.setdefault(digits(r["phone"]), {})[r["npi"]] = r
            by_addr.setdefault(street_key(r["address"] or "", r["zip"] or ""), {})[r["npi"]] = r

    # Messaging (endpoint) domains and affiliations. A domain shared by 25+ NPIs is an EHR / messaging vendor.
    dom_npis: dict[str, set[str]] = {}
    affil: dict[str, str] = {}
    for npi, typ, endpoint, affiliated, lbn, _ in (ends.iter_rows() if ends is not None else []):
        m = re.search(r"@([\w.-]+)$", endpoint or "") or re.search(r"https?://(?:www\.)?([\w.-]+)", endpoint or "")
        if m:
            dom_npis.setdefault(".".join(m.group(1).lower().split(".")[-2:]), set()).add(npi)
        if affiliated == "Y" and lbn:
            affil[npi] = lbn
    orgs = [r for r in rows.values() if r["entity"] == "2"]
    ao_n, parent_n, mail_n = {}, {}, {}
    for r in orgs:
        if r["ao_last"]:
            k = (r["ao_last"].upper(), (r["ao_first"] or "").upper())
            ao_n[k] = ao_n.get(k, 0) + 1
        if r["parent_lbn"]:
            parent_n[r["parent_lbn"].upper()] = parent_n.get(r["parent_lbn"].upper(), 0) + 1
        mk = (street_key(r["mail_address"] or "", ""), r["mail_state"])
        mail_n[mk] = mail_n.get(mk, 0) + 1

    def names_of(r):
        return _toks(r["org_name"]) | _toks(r["dba"]) | aliases.get(r["npi"], set())

    out = {}
    for p in places.iter_rows(named=True):
        cands = {}
        if p["phone"]:
            cands.update(by_phone.get(digits(p["phone"]), {}))
        cands.update(by_addr.get(street_key(p["address"], p["zip"]), {}))
        cands = list(cands.values())
        pt = _toks(p["name"])
        org = sorted((c for c in cands if c["entity"] == "2"), key=lambda c: -len(pt & names_of(c)))
        org = [c for c in org if (pt & names_of(c)) or len(org) == 1]
        if org:
            r = org[0]
            ao = ((r["ao_last"] or "").upper(), (r["ao_first"] or "").upper())
            doms = [d for d, s_ in dom_npis.items() if r["npi"] in s_ and 3 <= len(s_) < 25]
            out[p["id"]] = {
                "kind": "org", "npi": r["npi"], "ao_key": hashlib.sha1(("|".join(ao)).encode()).hexdigest()[:10] if r["ao_last"] else "", "org_name": r["org_name"], "ao_title": r["ao_title"], "ao_n": ao_n.get(ao, 1) if r["ao_last"] else 1,
                "parent": r["parent_lbn"], "parent_n": parent_n.get((r["parent_lbn"] or "").upper(), 0),
                "mail_state": r["mail_state"], "mail_city": r["mail_city"],
                "mail_n": mail_n.get((street_key(r["mail_address"] or "", ""), r["mail_state"]), 1),
                "il_n": len(il_locs.get(r["npi"], ())), "primary_state": r["state"], "affiliation": affil.get(r["npi"]),
                "ep_domain": doms[0] if doms else None, "ep_n": len(dom_npis[doms[0]]) if doms else 0,
            }
            continue
        solo = [c for c in cands if c["entity"] == "1" and c["last_name"] and c["last_name"].lower() in (p["name"] or "").lower()]
        if solo:
            out[p["id"]] = {"kind": "solo", "npi": solo[0]["npi"], "org_name": None, "ao_title": None, "ao_n": 1, "parent": None,
                            "parent_n": 0, "mail_state": solo[0]["mail_state"], "mail_city": solo[0]["mail_city"], "mail_n": 1,
                            "il_n": 1, "primary_state": solo[0]["state"], "affiliation": None, "ep_domain": None, "ep_n": 0}
    return out


STATUS_STAMP = "20050523-20260913"


def build_status(force: bool = False) -> pl.DataFrame:
    """Enumeration, last-update and deactivation dates for every dental NPI with a primary location in a loaded
    state. Kept separate from the NPI table so the registry matching does not change. Unpacks the 11.7 GB main
    file from the monthly archive, reads it with DuckDB, then deletes it."""
    import subprocess

    shared = paths.ensure(paths.SHARED)
    out = shared / "nppes_status.parquet"
    if out.exists() and not force:
        return pl.read_parquet(out)
    d = paths.RAW / "nppes"
    csv = d / f"npidata_pfile_{STATUS_STAMP}.csv"
    zips = sorted(d.glob("NPPES_*.zip"))
    if not csv.exists():
        with open(csv, "wb") as f:
            subprocess.run(["unzip", "-p", str(zips[-1]), csv.name], stdout=f, check=True)
    try:
        tax = " or ".join(f'regexp_matches("Healthcare Provider Taxonomy Code_{i}", \'{DENTAL_TAXONOMY}\')' for i in range(1, 16))
        duckdb.connect().execute(f"""copy (
            select "NPI" as npi, "Entity Type Code" as entity, "Provider Enumeration Date" as enumerated, "Last Update Date" as last_update,
                   "NPI Deactivation Reason Code" as deact_reason, "NPI Deactivation Date" as deact_date, "NPI Reactivation Date" as react_date,
                   "Provider Business Practice Location Address State Name" as state
            from read_csv('{csv}', header=true, all_varchar=true, ignore_errors=true)
            where ({tax})
              and "Provider Business Practice Location Address State Name" in ('IL', 'OH')
          ) to '{out}' (format parquet, compression zstd)""")
    finally:
        csv.unlink(missing_ok=True)
    return pl.read_parquet(out)
