import hashlib
import re

import duckdb
import polars as pl

from . import dates, paths
from .region import Region

STAMP = "20050523-20260913"
DENTAL_TAXONOMY = r"^(122|261QD)"
_TAX_SQL = " or ".join(f'regexp_matches("Healthcare Provider Taxonomy Code_{i}", \'{DENTAL_TAXONOMY}\')' for i in range(1, 16))
_STREET_SUBS = (
    (r"\b(street|st)\b", "st"), (r"\b(avenue|ave)\b", "ave"), (r"\b(road|rd)\b", "rd"), (r"\b(drive|dr)\b", "dr"),
    (r"\b(boulevard|blvd)\b", "blvd"), (r"\b(north|n)\b", "n"), (r"\b(south|s)\b", "s"), (r"\b(east|e)\b", "e"), (r"\b(west|w)\b", "w"),
)
GENERIC = {"dental", "dentistry", "dentist", "dds", "dmd", "pc", "ltd", "llc", "inc", "the", "of", "and", "family", "care", "center", "centre",
           "associates", "group", "clinic", "office", "dr", "orthodontics", "orthodontic", "oral", "surgery", "implant", "implants"}


def _read_csv(path) -> str:
    return f"read_csv('{path}', header=true, all_varchar=true, ignore_errors=true)"


def build_il(region: Region, force: bool = False):
    shared = paths.ensure(paths.SHARED)
    out = shared / f"nppes_{region.id}_dental.parquet"
    if out.exists() and not force:
        return pl.read_parquet(out)
    d, con = paths.RAW / "nppes", duckdb.connect()
    con.execute(f"""create temp table sec as select "NPI" as npi, "Provider Secondary Practice Location Address- Address Line 1" as address,
        "Provider Secondary Practice Location Address - City Name" as city, "Provider Secondary Practice Location Address - State Name" as state,
        left("Provider Secondary Practice Location Address - Postal Code", 5) as zip,
        "Provider Secondary Practice Location Address - Telephone Number" as phone
        from {_read_csv(d / f"pl_pfile_{STAMP}.csv")}
        where "Provider Secondary Practice Location Address - State Name" = '{region.state}'""")
    con.execute(f"""copy (
        select "NPI" as npi, "Entity Type Code" as entity, "Provider Organization Name (Legal Business Name)" as org_name,
               "Provider Other Organization Name" as dba, "Provider First Name" as first_name, "Provider Last Name (Legal Name)" as last_name,
               "Provider Credential Text" as credential, "Provider First Line Business Practice Location Address" as address,
               "Provider Business Practice Location Address City Name" as city, "Provider Business Practice Location Address State Name" as state,
               left("Provider Business Practice Location Address Postal Code", 5) as zip,
               "Provider Business Practice Location Address Telephone Number" as phone,
               "Provider First Line Business Mailing Address" as mail_address, "Provider Business Mailing Address City Name" as mail_city,
               "Provider Business Mailing Address State Name" as mail_state, "Authorized Official Last Name" as ao_last,
               "Authorized Official First Name" as ao_first, "Authorized Official Title or Position" as ao_title,
               "Authorized Official Telephone Number" as ao_phone, "Is Organization Subpart" as subpart,
               "Parent Organization LBN" as parent_lbn, "Parent Organization TIN" as parent_tin, "Healthcare Provider Taxonomy Code_1" as taxonomy
        from {_read_csv(d / f"npidata_pfile_{STAMP}.csv")}
        where ("NPI Deactivation Date" is null or "NPI Deactivation Date" = '') and ({_TAX_SQL})
          and ("Provider Business Practice Location Address State Name" = '{region.state}' or "NPI" in (select npi from sec))
      ) to '{out}' (format parquet, compression zstd)""")
    con.execute(f"create temp table main as select * from read_parquet('{out}')")
    con.execute(f"""copy (
        select npi, address, city, state, zip, phone, 'primary' as kind from main where state = '{region.state}'
        union all select npi, address, city, state, zip, phone, 'secondary' from sec where npi in (select npi from main)
      ) to '{shared / f"nppes_{region.id}_locations.parquet"}' (format parquet)""")
    con.execute(f"""copy (
        select "NPI" as npi, "Provider Other Organization Name" as name, "Provider Other Organization Name Type Code" as type_code
        from {_read_csv(d / f"othername_pfile_{STAMP}.csv")} where "NPI" in (select npi from main)
      ) to '{shared / f"nppes_{region.id}_othernames.parquet"}' (format parquet)""")
    con.execute(f"""copy (
        select "NPI" as npi, "Endpoint Type" as type, "Endpoint" as endpoint, "Affiliation" as affiliated,
               "Affiliation Legal Business Name" as affiliation_lbn, "Affiliation Address State" as affiliation_state
        from {_read_csv(d / f"endpoint_pfile_{STAMP}.csv")} where "NPI" in (select npi from main)
      ) to '{shared / f"nppes_{region.id}_endpoints.parquet"}' (format parquet)""")
    end = STAMP.split("-")[1]
    dates.record("npi", "US", f"{end[:4]}-{end[4:6]}-{end[6:]}")
    return pl.read_parquet(out)


def digits(s: str | None, n: int = 10) -> str:
    return re.sub(r"\D", "", s or "")[-n:]


def street_key(address: str, zip_: str) -> str:
    a = re.sub(r"\b(suite|ste|unit|apt|floor|fl|#)\b.*$", "", (address or "").lower())
    for pat, repl in _STREET_SUBS:
        a = re.sub(pat, repl, a)
    return re.sub(r"[^a-z0-9]", "", a) + (zip_ or "")[:5]


def _toks(s: str | None) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if t not in GENERIC and len(t) > 2}


def match_places(places: pl.DataFrame, n: pl.DataFrame, region_id: str = "il") -> dict[str, dict]:
    def opt(part: str):
        f = paths.SHARED / f"nppes_{region_id}_{part}.parquet"
        return pl.read_parquet(f).iter_rows() if f.exists() else None

    loc, other, ends = opt("locations"), opt("othernames"), opt("endpoints")
    rows = {r["npi"]: r for r in n.to_dicts()}
    aliases: dict[str, set[str]] = {}
    for npi, name, _ in (other or ()):
        aliases.setdefault(npi, set()).update(_toks(name))
    by_phone, by_addr, il_locs = {}, {}, {}
    loc_rows = ((npi, addr, z, ph) for npi, addr, _, _, z, ph, _ in loc) if loc is not None else ((r["npi"], r["address"], r["zip"], r["phone"]) for r in rows.values())
    for npi, address, zip_, phone in loc_rows:
        if not (r := rows.get(npi)):
            continue
        sk = street_key(address or "", zip_ or "")
        if loc is not None:
            il_locs.setdefault(npi, set()).add(sk)
        if ph := digits(phone):
            by_phone.setdefault(ph, {})[npi] = r
        by_addr.setdefault(sk, {})[npi] = r

    dom_npis: dict[str, set[str]] = {}
    npi_doms: dict[str, list[str]] = {}
    affil: dict[str, str] = {}
    for npi, _, endpoint, affiliated, lbn, _ in (ends or ()):
        if m := (re.search(r"@([\w.-]+)$", endpoint or "") or re.search(r"https?://(?:www\.)?([\w.-]+)", endpoint or "")):
            dom = ".".join(m.group(1).lower().split(".")[-2:])
            dom_npis.setdefault(dom, set()).add(npi)
            if dom not in npi_doms.setdefault(npi, []):
                npi_doms[npi].append(dom)
        if affiliated == "Y" and lbn:
            affil[npi] = lbn
    ao_n, parent_n, mail_n = {}, {}, {}
    for r in rows.values():
        if r["entity"] != "2":
            continue
        if r["ao_last"]:
            k = (r["ao_last"].upper(), (r["ao_first"] or "").upper())
            ao_n[k] = ao_n.get(k, 0) + 1
        if r["parent_lbn"]:
            pk = r["parent_lbn"].upper()
            parent_n[pk] = parent_n.get(pk, 0) + 1
        mk = (street_key(r["mail_address"] or "", ""), r["mail_state"])
        mail_n[mk] = mail_n.get(mk, 0) + 1

    def names_of(r):
        return _toks(r["org_name"]) | _toks(r["dba"]) | aliases.get(r["npi"], set())

    out = {}
    for p in places.iter_rows(named=True):
        cands = {**(by_phone.get(digits(p["phone"]), {}) if p["phone"] else {}), **by_addr.get(street_key(p["address"], p["zip"]), {})}.values()
        pt = _toks(p["name"])
        org = sorted((c for c in cands if c["entity"] == "2"), key=lambda c: -len(pt & names_of(c)))
        org = [c for c in org if (pt & names_of(c)) or len(org) == 1]
        if org:
            r = org[0]
            ao = ((r["ao_last"] or "").upper(), (r["ao_first"] or "").upper())
            doms = [d for d in npi_doms.get(r["npi"], ()) if 3 <= len(dom_npis[d]) < 25]  # 25+ = EHR/messaging vendor
            out[p["id"]] = {
                "kind": "org", "npi": r["npi"], "ao_key": hashlib.sha1(("|".join(ao)).encode()).hexdigest()[:10] if r["ao_last"] else "",
                "org_name": r["org_name"], "ao_title": r["ao_title"], "ao_n": ao_n.get(ao, 1) if r["ao_last"] else 1,
                "parent": r["parent_lbn"], "parent_n": parent_n.get((r["parent_lbn"] or "").upper(), 0),
                "mail_state": r["mail_state"], "mail_city": r["mail_city"],
                "mail_n": mail_n.get((street_key(r["mail_address"] or "", ""), r["mail_state"]), 1),
                "il_n": len(il_locs.get(r["npi"], ())), "primary_state": r["state"], "affiliation": affil.get(r["npi"]),
                "ep_domain": doms[0] if doms else None, "ep_n": len(dom_npis[doms[0]]) if doms else 0,
            }
        elif solo := [c for c in cands if c["entity"] == "1" and c["last_name"] and c["last_name"].lower() in (p["name"] or "").lower()]:
            s = solo[0]
            out[p["id"]] = {"kind": "solo", "npi": s["npi"], "org_name": None, "ao_title": None, "ao_n": 1, "parent": None,
                            "parent_n": 0, "mail_state": s["mail_state"], "mail_city": s["mail_city"], "mail_n": 1,
                            "il_n": 1, "primary_state": s["state"], "affiliation": None, "ep_domain": None, "ep_n": 0}
    return out


def build_status(force: bool = False) -> pl.DataFrame:
    import subprocess

    out = paths.ensure(paths.SHARED) / "nppes_status.parquet"
    if out.exists() and not force:
        return pl.read_parquet(out)
    d = paths.RAW / "nppes"
    csv = d / f"npidata_pfile_{STAMP}.csv"
    if not csv.exists():
        with open(csv, "wb") as f:
            subprocess.run(["unzip", "-p", str(sorted(d.glob("NPPES_*.zip"))[-1]), csv.name], stdout=f, check=True)
    try:
        duckdb.connect().execute(f"""copy (
            select "NPI" as npi, "Entity Type Code" as entity, "Provider Enumeration Date" as enumerated, "Last Update Date" as last_update,
                   "NPI Deactivation Reason Code" as deact_reason, "NPI Deactivation Date" as deact_date, "NPI Reactivation Date" as react_date,
                   "Provider Business Practice Location Address State Name" as state
            from {_read_csv(csv)} where ({_TAX_SQL}) and "Provider Business Practice Location Address State Name" in ('IL', 'OH')
          ) to '{out}' (format parquet, compression zstd)""")
    finally:
        csv.unlink(missing_ok=True)
    return pl.read_parquet(out)
