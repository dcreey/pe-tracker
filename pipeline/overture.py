"""Dentists and veterinarians from Overture Maps Places (free, open GeoParquet on S3).

One bbox + state query against the latest release, cached to raw/overture/{release}_{state}.parquet
(the scan takes a few minutes, so it only runs once per release). Rows are normalized to the
same facility schema as the CMS sources and add a `website` for the scrape step.
"""

import duckdb
import httpx
import polars as pl

from . import paths
from .cms import SCHEMA, _clean
from .region import Region

CATALOG = "https://stac.overturemaps.org/catalog.json"
# Overture's own category names ("dental_clinic" is by far the biggest dental one, and does not
# contain the word "dentist"). Labs, supply stores and schools are deliberately left out.
INDUSTRY = {
    "dental_clinic": "dentist", "general_dentistry": "dentist", "cosmetic_dentistry": "dentist",
    "pediatric_dentistry": "dentist", "orthodontics": "dentist", "oral_and_maxillofacial_surgery": "dentist",
    "endodontics": "dentist", "periodontics": "dentist", "dental_hygiene": "dentist",
    "veterinarian": "veterinarian", "animal_hospital": "veterinarian", "veterinary_care": "veterinarian",
    "emergency_pet_hospital": "veterinarian",
}
# Rough state bounding boxes keep the S3 scan small; the exact filter is the address region.
BBOX = {"IL": (-91.6, 36.9, -87.4, 42.6)}


def latest_release() -> str:
    return httpx.get(CATALOG, timeout=30).json()["latest"]


def fetch(region: Region, force: bool = False) -> pl.DataFrame:
    release = latest_release()
    cache = paths.ensure(paths.RAW / "overture") / f"{release}_{region.state}.parquet"
    if cache.exists() and not force:
        return pl.read_parquet(cache)
    xmin, ymin, xmax, ymax = BBOX[region.state]
    cats = ",".join(f"'{c}'" for c in INDUSTRY)
    con = duckdb.connect()
    con.execute("install httpfs; load httpfs; install spatial; load spatial; set s3_region='us-west-2';")
    src = f"read_parquet('s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*', hive_partitioning=1)"
    print(f"  scanning Overture {release} (a few minutes)", flush=True)
    df = con.execute(f"""
        select id, names['primary'] as name, taxonomy['primary'] as category, websites[1] as website,
               phones[1] as phone, addresses[1]['freeform'] as address, addresses[1]['locality'] as city,
               addresses[1]['postcode'] as zip, ST_Y(geometry) as lat, ST_X(geometry) as lon, confidence,
               brand['names']['primary'] as brand
        from {src}
        where bbox['xmin'] between {xmin} and {xmax} and bbox['ymin'] between {ymin} and {ymax}
          and addresses[1]['region'] = '{region.state}' and taxonomy['primary'] in ({cats})
          and coalesce(operating_status, 'open') != 'closed'
    """).pl()
    df.write_parquet(cache)
    return df


def rows(region: Region, force: bool = False) -> list[dict]:
    out = []
    for r in fetch(region, force).iter_rows(named=True):
        industry = INDUSTRY[r["category"]]
        out.append({
            "id": f"{industry}:{r['id']}", "industry": industry, "name": _clean(r["name"]),
            "address": _clean(r["address"]), "city": _clean(r["city"]), "state": region.state,
            "zip": _clean(r["zip"])[:5], "phone": _clean(r["phone"]), "profit_status": "unknown",
            "size": None, "size_unit": None, "rating": None, "chain": _clean(r["brand"]), "chain_size": None,
            "owners": [], "source": "Overture Maps Places", "source_id": r["id"],
            "website": _clean(r["website"]), "lat": r["lat"], "lon": r["lon"],
        })
    return out
