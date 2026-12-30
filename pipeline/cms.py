"""Facility lists from CMS Provider Data (public, no key).

One source per industry, all normalized to the same facility schema so the rest of the
pipeline and the site never care which industry a row came from:

  id, industry, name, address, city, state, zip, phone, profit_status, size, size_unit,
  rating, chain, owners, source, source_id

`chain` is the operator/chain name when the source gives one; `owners` is a list of
organization owners (nursing homes only, from the federal ownership disclosure).
"""

import json
import re
from datetime import date, datetime, timedelta

import httpx
import polars as pl

from . import dates, paths
from .region import Region

API = "https://data.cms.gov/provider-data/api/1/datastore/query/{ds}/0"
PAGE = 1500  # the API caps a page at 1500 rows

DATASETS = {
    "nursing_home": "4pq5-n9py",  # Provider Information
    "nursing_home_owners": "y2hd-n93e",  # Ownership
    "dialysis": "23ew-n7w9",
    "hospice": "yc9t-dgbk",
    "home_health": "6jpm-sxkc",
}

# dataset -> its name in config/source_dates.json
SOURCE = {"nursing_home": "cms_nursing_home", "nursing_home_owners": "cms_nursing_home", "dialysis": "cms_dialysis",
          "hospice": "cms_hospice", "home_health": "cms_home_health"}

# One organization named in a facility's ownership disclosure. `role` is CMS's wording
# simplified to owner / manager / affiliate / other; `pct` is None when CMS gives no number.
OWNER = pl.Struct({"name": pl.String, "role": pl.String, "pct": pl.Float64, "since": pl.String, "flags": pl.List(pl.String)})

SCHEMA = {
    "id": pl.String, "industry": pl.String, "name": pl.String, "address": pl.String,
    "city": pl.String, "state": pl.String, "zip": pl.String, "phone": pl.String,
    "profit_status": pl.String, "size": pl.Int64, "size_unit": pl.String, "rating": pl.Float64,
    "chain": pl.String, "chain_size": pl.Int64,
    "owners": pl.List(OWNER), "source": pl.String, "source_id": pl.String,
    "website": pl.String, "lat": pl.Float64, "lon": pl.Float64,
    "ownership_known": pl.Boolean, "place_confidence": pl.Float64, "change_note": pl.String,
    "website_source": pl.String, "category": pl.String, "alternates": pl.String,
}


def fetch(ds: str, state: str, force: bool = False) -> list[dict]:
    """All rows of one CMS dataset for a state, cached under raw/cms/."""
    cache = paths.ensure(paths.RAW / "cms") / f"{ds}_{state}.json"
    if cache.exists() and not force:
        return json.loads(cache.read_text())
    rows: list[dict] = []
    with httpx.Client(timeout=120) as client:
        while True:
            body = {
                "limit": PAGE, "offset": len(rows), "results": True,
                "conditions": [{"property": "state", "value": state, "operator": "="}],
            }
            r = client.post(API.format(ds=ds), json=body)
            r.raise_for_status()
            page = r.json()["results"]
            rows += page
            if len(page) < PAGE:
                break
    cache.write_text(json.dumps(rows))
    own = [r["processing_date"] for r in rows if r.get("processing_date")]  # only the nursing home files carry a date
    dates.record(next(SOURCE[k] for k, v in DATASETS.items() if v == ds), state, min(own, default=None))
    return rows


def _num(v, cast=float):
    try:
        return cast(float(v))
    except (TypeError, ValueError):
        return None


def _profit(v: str | None) -> str:
    """Collapse CMS's many ownership labels to profit / nonprofit / government / unknown."""
    s = (v or "").lower()
    if "non" in s and "profit" in s:
        return "nonprofit"
    if "profit" in s:
        return "profit"
    if "government" in s or "state" in s or "county" in s or "city" in s:
        return "government"
    return "unknown"


def _clean(v: str | None) -> str:
    v = (v or "").strip()
    return "" if v in {"-", "N/A", "nan"} else v


def _row(industry: str, source_id: str, name, address, city, state, zip_, phone, profit, **kw) -> dict:
    return {
        "id": f"{industry}:{source_id}", "industry": industry, "name": _clean(name).title(),
        "address": _clean(address).title(), "city": _clean(city).title(), "state": state,
        "zip": _clean(zip_)[:5], "phone": _clean(phone), "profit_status": _profit(profit),
        "size": kw.get("size"), "size_unit": kw.get("size_unit"), "rating": kw.get("rating"),
        "chain": _clean(kw.get("chain")), "chain_size": kw.get("chain_size"), "owners": kw.get("owners") or [],
        "source": kw["source"], "source_id": source_id,
        "website": "", "lat": None, "lon": None, "ownership_known": industry in ("nursing_home", "dialysis"),
        "place_confidence": None, "change_note": kw.get("change_note", ""), "website_source": "", "category": "", "alternates": "",
    }


def _role(raw: str) -> str:
    r = raw.upper()
    if "OWNERSHIP INTEREST" in r:
        return "owner"
    if "MANAGERIAL" in r or "MANAGING" in r:
        return "manager"
    if "ADP OF THE SNF" in r:
        return "affiliate"
    return "other"


def _pct(raw: str) -> float | None:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*%\s*", raw or "")
    return float(m.group(1)) if m else None


def nursing_homes(region: Region, force: bool) -> list[dict]:
    info = fetch(DATASETS["nursing_home"], region.state, force)
    owners: dict[str, dict[tuple, dict]] = {}
    for o in fetch(DATASETS["nursing_home_owners"], region.state, force):
        if o["owner_type"] != "Organization":  # individuals are left out: noise, and personal data
            continue
        since = re.sub(r"^since\s+", "", o.get("association_date") or "")
        role = _role(o["role_played_by_owner_or_manager_in_facility"])
        entry = {"name": o["owner_name"].strip(), "role": role, "pct": _pct(o["ownership_percentage"]), "since": since, "flags": []}
        owners.setdefault(o["cms_certification_number_ccn"], {})[(entry["name"], role)] = entry
    out = []
    for r in info:
        ccn = r["cms_certification_number_ccn"]
        out.append(_row(
            "nursing_home", ccn, r["provider_name"], r["provider_address"], r["citytown"], r["state"],
            r["zip_code"], r["telephone_number"], r["ownership_type"],
            size=_num(r["number_of_certified_beds"], int), size_unit="beds",
            rating=_num(r.get("overall_rating")), chain=r["chain_name"],
            change_note="CMS reports this nursing home changed ownership in the last 12 months" if r.get("provider_changed_ownership_in_last_12_months") == "Y" else "", chain_size=_num(r.get("number_of_facilities_in_chain"), int),
            owners=sorted(owners.get(ccn, {}).values(), key=lambda e: (e["role"] != "owner", -(e["pct"] or 0), e["name"])),
            source="CMS Nursing Home Provider Information + Ownership",
        ))
    return out


def dialysis(region: Region, force: bool) -> list[dict]:
    out = []
    for r in fetch(DATASETS["dialysis"], region.state, force):
        chain = r["chain_organization"]
        out.append(_row(
            "dialysis", r["cms_certification_number_ccn"], r["facility_name"], r["address_line_1"],
            r["citytown"], r["state"], r["zip_code"], r["telephone_number"], r["profit_or_nonprofit"],
            size=_num(r["of_dialysis_stations"], int), size_unit="stations", rating=_num(r["five_star"]),
            chain="" if chain.lower() in {"independent", ""} else chain, source="CMS Dialysis Facility Compare",
        ))
    return out


def hospice(region: Region, force: bool) -> list[dict]:
    return [
        _row("hospice", r["cms_certification_number_ccn"], r["facility_name"], r["address_line_1"],
             r["citytown"], r["state"], r["zip_code"], r["telephone_number"], r["ownership_type"],
             source="CMS Hospice General Information")
        for r in fetch(DATASETS["hospice"], region.state, force)
    ]


def home_health(region: Region, force: bool) -> list[dict]:
    return [
        _row("home_health", r["cms_certification_number_ccn"], r["provider_name"], r["address"],
             r["citytown"], r["state"], r["zip_code"], r["telephone_number"], r["type_of_ownership"],
             rating=_num(r.get("quality_of_patient_care_star_rating")),
             source="CMS Home Health Care Agencies")
        for r in fetch(DATASETS["home_health"], region.state, force)
    ]


LOADERS = {"nursing_home": nursing_homes, "dialysis": dialysis, "hospice": hospice, "home_health": home_health}


def enrich_from_pecos(rows: list[dict], force: bool) -> None:
    """Hospice/home-health owners and nursing-home owner flags from the PECOS All Owners files."""
    from . import pecos

    national = []
    for industry in ("hospice", "home_health", "nursing_home"):
        by_ccn, known, counts = pecos.load(industry, force)
        national += [{"industry": industry, "key": k, "n": n} for k, n in counts.items()]
        hit = 0
        for r in rows:
            if r["industry"] != industry:
                continue
            recs = by_ccn.get(r["source_id"], [])
            if industry == "nursing_home":  # keep CMS provider-data owners; add the self-reported flags
                flags = {x["name"].upper(): x["flags"] for x in recs}
                for o in r["owners"]:
                    o["flags"] = flags.get(o["name"].upper(), [])
                have = {o["name"].upper() for o in r["owners"]}
                r["owners"] += [{"name": x["name"], "role": _role(x["role"]), "pct": x["pct"], "since": x["since"], "flags": x["flags"]}
                                for x in recs if x["name"].upper() not in have]
                continue
            r["owners"] = sorted(
                ({"name": x["name"], "role": _role(x["role"]), "pct": x["pct"], "since": x["since"], "flags": x["flags"]} for x in recs),
                key=lambda e: (e["role"] != "owner", -(e["pct"] or 0), e["name"]))
            r["ownership_known"] = r["source_id"] in known
            hit += r["ownership_known"]
        print(f"  {industry}: PECOS owner records for {hit}" if industry != "nursing_home" else f"  {industry}: PECOS flags merged", flush=True)
    pl.DataFrame(national, schema={"industry": pl.String, "key": pl.String, "n": pl.Int64}).write_parquet(paths.ensure(paths.SHARED) / "owner_national.parquet")


def _parse_date(s: str):
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
    return None


def add_change_notes(rows: list[dict], months: int = 24) -> None:
    """Flag facilities where an owner became associated recently: a likely acquisition."""
    cutoff = date.today() - timedelta(days=months * 30)
    for r in rows:
        if r["change_note"]:
            continue
        recent = [(d, o["name"]) for o in r["owners"] if o["role"] == "owner" and (d := _parse_date(o["since"] or "")) and d >= cutoff]
        if recent:
            d, name = max(recent)
            r["change_note"] = f"Owner {name} became associated {d.strftime('%b %Y')} (within the last {months // 12} years)"


def run(region: Region, force: bool = False) -> None:
    from . import overture

    rows = []
    for industry, loader in LOADERS.items():
        got = loader(region, force)
        print(f"  {industry}: {len(got)} facilities", flush=True)
        rows += got
    enrich_from_pecos(rows, force)
    add_change_notes(rows)
    got = overture.rows(region, force)
    print(f"  dentist + veterinarian (Overture): {len(got)} places", flush=True)
    rows += got
    path = region.staged / "facilities.parquet"
    pl.DataFrame(rows, schema=SCHEMA).write_parquet(path)
    print(f"wrote {path}")
