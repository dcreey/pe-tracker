"""CMS PECOS "All Owners" files for hospice, home health and nursing homes.

These are the federal enrollment records, and they carry what the provider-data tables don't:
owner organizations for hospice and home health, and the owner's own self-reported type
(private equity company, investment firm, REIT, holding company, management company ...).
Every owner in the nation is read, so owners can also be counted nationwide (not just in IL).

Cached under raw/pecos/ as slim Parquet (organizations only; individuals are not kept except
to know that a facility *has* owner records).
"""

import httpx
import polars as pl

from . import dates, paths
from .names import slug

API = "https://data.cms.gov/data-api/v1/dataset/{uuid}/data"
PAGE = 5000
# industry -> (All Owners dataset, Enrollments dataset)
DATASETS = {
    "hospice": ("e983965e-1603-4cb8-82b5-c40090e380d1", "25704213-e833-4b8b-9dbc-58dd17149209"),
    "home_health": ("fc009b2d-7846-44b1-b4a1-692f0c143879", "15f64ab4-3172-4a27-b589-ebd67a6d28aa"),
    "nursing_home": ("afe44b85-cc6d-40d7-b5df-00ae8910d1d2", "5f2c306f-3b1c-42cd-b037-187b2ce22126"),
}
FLAGS = {  # PECOS column -> our flag
    "PRIVATE EQUITY COMPANY - OWNER": "private_equity",
    "INVESTMENT FIRM - OWNER": "investment_firm",
    "REIT - OWNER": "reit",
    "HOLDING COMPANY - OWNER": "holding_company",
    "MANAGEMENT SERVICES COMPANY - OWNER": "management_company",
    "CHAIN HOME OFFICE - OWNER": "chain_office",
}
FLAG_LABELS = {
    "private_equity": "a private equity company", "investment_firm": "an investment firm", "reit": "a REIT",
    "holding_company": "a holding company", "management_company": "a management services company",
    "chain_office": "a chain home office",
}


def _pages(uuid: str):
    offset = 0
    with httpx.Client(timeout=120) as client:
        while True:
            r = client.get(API.format(uuid=uuid), params={"size": PAGE, "offset": offset})
            r.raise_for_status()
            rows = r.json()
            yield from rows
            if len(rows) < PAGE:
                return
            offset += PAGE


def owners(industry: str, force: bool = False) -> pl.DataFrame:
    """Nationwide organization owners: enrollment_id, owner, role, pct, since, flags."""
    cache = paths.ensure(paths.RAW / "pecos") / f"{industry}_owners.parquet"
    ids_cache = paths.RAW / "pecos" / f"{industry}_enrollments_with_owners.parquet"
    if cache.exists() and ids_cache.exists() and not force:
        return pl.read_parquet(cache)
    out, with_owners = [], set()
    for r in _pages(DATASETS[industry][0]):
        with_owners.add(r["ENROLLMENT ID"])
        if r["TYPE - OWNER"] != "O" or not r["ORGANIZATION NAME - OWNER"].strip():
            continue
        pct = r["PERCENTAGE OWNERSHIP"].strip()
        out.append({
            "enrollment_id": r["ENROLLMENT ID"], "name": r["ORGANIZATION NAME - OWNER"].strip(),
            "role": r["ROLE TEXT - OWNER"], "pct": float(pct) if pct.replace(".", "", 1).isdigit() else None,
            "since": r["ASSOCIATION DATE - OWNER"], "flags": [f for col, f in FLAGS.items() if r.get(col) == "Y"],
            "owned_by_org": r.get("OWNED BY ANOTHER ORG OR IND - OWNER") == "Y",
        })
    schema = {"enrollment_id": pl.String, "name": pl.String, "role": pl.String, "pct": pl.Float64, "since": pl.String,
              "flags": pl.List(pl.String), "owned_by_org": pl.Boolean}
    df = pl.DataFrame(out, schema=schema)
    df.write_parquet(cache)
    pl.DataFrame({"enrollment_id": sorted(with_owners)}).write_parquet(ids_cache)
    dates.record(f"owners_{industry}", "US")  # the API doesn't say which release it serves
    return df


def enrollments(industry: str, force: bool = False) -> dict[str, str]:
    """enrollment_id -> CCN (the key CMS's provider-data tables use)."""
    cache = paths.ensure(paths.RAW / "pecos") / f"{industry}_enrollments.parquet"
    if not cache.exists() or force:
        rows = [{"enrollment_id": r["ENROLLMENT ID"], "ccn": r.get("CCN", "")} for r in _pages(DATASETS[industry][1])]
        pl.DataFrame(rows, schema={"enrollment_id": pl.String, "ccn": pl.String}).write_parquet(cache)
    return {e: c for e, c in pl.read_parquet(cache).iter_rows() if c}


def load(industry: str, force: bool = False) -> tuple[dict[str, list[dict]], set[str], dict[str, int]]:
    """(owners by CCN, CCNs that have any owner record, nationwide facility count per owner slug)."""
    df = owners(industry, force)
    e2c = enrollments(industry, force)
    with_owners = set(pl.read_parquet(paths.RAW / "pecos" / f"{industry}_enrollments_with_owners.parquet")["enrollment_id"])
    known = {e2c[e] for e in with_owners if e in e2c}
    by_ccn: dict[str, dict[tuple, dict]] = {}
    national: dict[str, set[str]] = {}
    for r in df.iter_rows(named=True):
        national.setdefault(slug(r["name"]), set()).add(r["enrollment_id"])
        ccn = e2c.get(r["enrollment_id"])
        if ccn:
            by_ccn.setdefault(ccn, {})[(r["name"], r["role"])] = r
    return {c: list(v.values()) for c, v in by_ccn.items()}, known, {k: len(v) for k, v in national.items()}
