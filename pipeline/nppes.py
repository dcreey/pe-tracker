"""NPPES (the NPI registry) for Illinois dental practices.

Filters the monthly full file (download.cms.gov/nppes, ~12 GB unpacked) to Illinois dental
records once, keeps the slim result as Parquet, and joins it to our dentist places by phone and
address. What it adds, with no website needed: the practice's NPI, its legal / DBA name, the
*authorized official* who signed its enrollment, the mailing address (often a corporate office,
possibly out of state) and the parent organization, so groups show up as many practices sharing
one official, mailing address or parent.

Veterinarians are not covered: NPPES enumerates human health care providers.
"""

import re

import duckdb
import polars as pl

from . import paths
from .region import Region

CSV = "npidata_pfile_20050523-20260913.csv"
DENTAL_TAXONOMY = r"^(122|261QD)"  # dentists and specialists (122...), dental clinics/centers (261QD...)


def build_il(region: Region, force: bool = False):
    out = paths.ensure(paths.SHARED) / f"nppes_{region.id}_dental.parquet"
    if out.exists() and not force:
        return pl.read_parquet(out)
    src = paths.RAW / "nppes" / CSV
    con = duckdb.connect()
    tax = " or ".join(f'regexp_matches("Healthcare Provider Taxonomy Code_{i}", \'{DENTAL_TAXONOMY}\')' for i in range(1, 16))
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
          from read_csv('{src}', header=true, all_varchar=true, ignore_errors=true)
          where "Provider Business Practice Location Address State Name" = '{region.state}'
            and ("NPI Deactivation Date" is null or "NPI Deactivation Date" = '')
            and ({tax})
        ) to '{out}' (format parquet, compression zstd)
    """)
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


def match_places(places: pl.DataFrame, n: pl.DataFrame) -> dict[str, dict]:
    """place id -> registry facts. Organizations match by phone or street address (the best name
    overlap wins); a place with no organization record can still match a solo practitioner."""
    rows = n.to_dicts()
    by_phone, by_addr = {}, {}
    for r in rows:
        if digits(r["phone"]):
            by_phone.setdefault(digits(r["phone"]), []).append(r)
        by_addr.setdefault(street_key(r["address"] or "", r["zip"] or ""), []).append(r)
    orgs = [r for r in rows if r["entity"] == "2"]
    ao_n, parent_n, mail_n = {}, {}, {}
    for r in orgs:
        if r["ao_last"]:
            ao_n[(r["ao_last"].upper(), (r["ao_first"] or "").upper())] = ao_n.get((r["ao_last"].upper(), (r["ao_first"] or "").upper()), 0) + 1
        if r["parent_lbn"]:
            parent_n[r["parent_lbn"].upper()] = parent_n.get(r["parent_lbn"].upper(), 0) + 1
        mk = (street_key(r["mail_address"] or "", ""), r["mail_state"])
        mail_n[mk] = mail_n.get(mk, 0) + 1

    out = {}
    for p in places.iter_rows(named=True):
        cands = {id(r): r for r in by_phone.get(digits(p["phone"]), [])} if p["phone"] else {}
        cands.update({id(r): r for r in by_addr.get(street_key(p["address"], p["zip"]), [])})
        cands = list(cands.values())
        pt = _toks(p["name"])
        org = sorted((c for c in cands if c["entity"] == "2"), key=lambda c: -len(pt & (_toks(c["org_name"]) | _toks(c["dba"]))))
        org = [c for c in org if (pt & (_toks(c["org_name"]) | _toks(c["dba"]))) or len(org) == 1]
        if org:
            r = org[0]
            ao = ((r["ao_last"] or "").upper(), (r["ao_first"] or "").upper())
            out[p["id"]] = {
                "kind": "org", "npi": r["npi"], "org_name": r["org_name"], "ao_title": r["ao_title"], "ao_n": ao_n.get(ao, 1) if r["ao_last"] else 1,
                "parent": r["parent_lbn"], "parent_n": parent_n.get((r["parent_lbn"] or "").upper(), 0),
                "mail_state": r["mail_state"], "mail_city": r["mail_city"],
                "mail_n": mail_n.get((street_key(r["mail_address"] or "", ""), r["mail_state"]), 1),
            }
            continue
        solo = [c for c in cands if c["entity"] == "1" and c["last_name"] and c["last_name"].lower() in (p["name"] or "").lower()]
        if solo:
            out[p["id"]] = {"kind": "solo", "npi": solo[0]["npi"], "org_name": None, "ao_title": None, "ao_n": 1, "parent": None,
                            "parent_n": 0, "mail_state": solo[0]["mail_state"], "mail_city": solo[0]["mail_city"], "mail_n": 1}
    return out
