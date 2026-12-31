import re

import duckdb
import httpx
import polars as pl

from . import dates, paths
from .candidates import FREE_MAIL
from .cms import _clean
from .nppes import digits
from .region import Region

CATALOG = "https://stac.overturemaps.org/catalog.json"
PLACES = "s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"
INDUSTRY = {
    "dental_clinic": "dentist", "general_dentistry": "dentist", "cosmetic_dentistry": "dentist",
    "pediatric_dentistry": "dentist", "orthodontics": "dentist", "oral_and_maxillofacial_surgery": "dentist",
    "endodontics": "dentist", "periodontics": "dentist", "prosthodontics": "dentist", "dental_hygiene": "dentist",
    "veterinarian": "veterinarian", "animal_hospital": "veterinarian", "veterinary_care": "veterinarian",
    "emergency_pet_hospital": "veterinarian",
}
GENERIC = ("health_care", "outpatient_care_facility", "doctors_office", "hospital", "animal_or_pet_service",
           "pet_groomer", "pet_store", "pet_sitting", "pet_boarding")
VET_NAME = r"veterinar|animal (hospital|clinic|medical|care)|vet clinic|pet hospital|\bvets?\b"
DENTAL_NAME = r"dental|dentist|dentistry|orthodon|periodon|endodon|oral surg|prosthodon"
NOT_A_CLINIC = r"\blabs?\b|laborator|suppl(y|ies)|school|academy|college|universit|insurance|association|software|marketing|consult|products|manufactur|institute|society|foundation|assisting|education|studio"
BBOX = {"IL": (-91.6, 36.9, -87.4, 42.6), "OH": (-84.9, 38.3, -80.4, 42.4)}


def latest_release() -> str:
    return httpx.get(CATALOG, timeout=30).raise_for_status().json()["latest"]


def fetch(region: Region, force: bool = False) -> pl.DataFrame:
    release = latest_release()
    cache = paths.ensure(paths.RAW / "overture") / f"{release}_{region.state}.parquet"
    if cache.exists() and not force:
        return pl.read_parquet(cache)
    xmin, ymin, xmax, ymax = BBOX[region.state]
    cats, generic = ",".join(f"'{c}'" for c in INDUSTRY), ",".join(f"'{c}'" for c in GENERIC)
    con = duckdb.connect()
    con.execute("install httpfs; load httpfs; install spatial; load spatial; set s3_region='us-west-2';")
    print(f"  scanning Overture {release} (a few minutes)", flush=True)
    df = con.sql(f"""
        select id, names['primary'] as name, taxonomy['primary'] as category, websites[1] as website,
               phones[1] as phone, addresses[1]['freeform'] as address, addresses[1]['locality'] as city,
               addresses[1]['postcode'] as zip, ST_Y(geometry) as lat, ST_X(geometry) as lon, confidence,
               brand['names']['primary'] as brand, operating_status, emails[1] as email, phones as phones,
               taxonomy['alternates'] as alternates
        from read_parquet('{PLACES.format(release=release)}', hive_partitioning=1)
        where bbox['xmin'] between {xmin} and {xmax} and bbox['ymin'] between {ymin} and {ymax}
          and addresses[1]['region'] = '{region.state}'
          and (taxonomy['primary'] in ({cats})
               or (taxonomy['primary'] in ({generic}) and regexp_matches(names['primary'], '{VET_NAME}|{DENTAL_NAME}', 'i')
                   and not regexp_matches(names['primary'], '{NOT_A_CLINIC}', 'i')))
          and coalesce(operating_status, 'open') not in ('permanently_closed', 'temporarily_closed', 'closed')
    """).pl()
    df.write_parquet(cache)
    dates.record("overture", region.state, release[:10])
    return df


def _tokens(s: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(t) > 2 and t not in {"dental", "dentistry", "animal", "hospital", "veterinary", "clinic", "the", "and", "care", "pet", "vet", "family", "center"}}


def _keys(r: dict, raw: dict[str, dict]) -> list[str]:
    phones = {digits(r["phone"])} | {digits(x) for x in ((raw.get(r["source_id"]) or {}).get("phones") or [])}
    return ["a" + re.sub(r"\W+", "", f"{r['address']}{r['zip']}".lower())] + ["p" + k for k in phones - {""}]


def fill_websites(rows: list[dict], raw: dict[str, dict]) -> int:
    by_key: dict[str, list[dict]] = {}
    for r in rows:
        for k in _keys(r, raw):
            by_key.setdefault(k, []).append(r)
    filled = 0
    for r in rows:
        if r["website"]:
            continue
        email = (raw.get(r["source_id"]) or {}).get("email") or ""
        dom = email.split("@")[-1].strip().lower() if "@" in email else ""
        if dom and dom not in FREE_MAIL and "." in dom:
            r["website"], r["website_source"] = f"https://{dom}", "email domain"
            filled += 1
            continue
        for k in _keys(r, raw):
            sib = [x for x in by_key.get(k, []) if x is not r and x["website"] and (_tokens(x["name"]) & _tokens(r["name"]))]
            if sib:
                r["website"], r["website_source"] = sib[0]["website"], "another listing at the same phone/address"
                filled += 1
                break
    return filled


def rows(region: Region, force: bool = False) -> list[dict]:
    df = fetch(region, force)
    raw = {r["id"]: r for r in df.iter_rows(named=True)}
    out = [{
        "id": f"{(ind := INDUSTRY.get(r['category']) or ('veterinarian' if re.search(VET_NAME, r['name'] or '', re.I) else 'dentist'))}:{r['id']}",
        "industry": ind, "name": _clean(r["name"]), "address": _clean(r["address"]), "city": _clean(r["city"]),
        "state": region.state, "zip": _clean(r["zip"])[:5], "phone": _clean(r["phone"]), "profit_status": "unknown",
        "size": None, "size_unit": None, "rating": None, "chain": _clean(r["brand"]), "chain_size": None,
        "owners": [], "source": "Overture Maps Places", "source_id": r["id"], "category": r["category"],
        "alternates": ",".join(r["alternates"] or []), "website": _clean(r["website"]), "website_source": "",
        "lat": r["lat"], "lon": r["lon"], "place_confidence": r["confidence"], "ownership_known": False, "change_note": "",
    } for r in df.iter_rows(named=True)]
    print(f"  recovered {fill_websites(out, raw)} missing websites from email domains / sibling listings", flush=True)
    return out
