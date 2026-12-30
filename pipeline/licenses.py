"""Illinois professional licenses (dentists, dental specialists, veterinarians) from the state's open data portal
(IDFPR via data.illinois.gov, dataset pzzh-kp68). A listing named after one person ("Dr. Jane Smith, DDS") whose
license is no longer active is probably a retired, moved or closed practice, or an old listing the practice kept.
Ohio has no comparable open dataset, so this check covers Illinois only."""

import re
from collections import defaultdict
from datetime import datetime

import httpx
import polars as pl

from . import dates, paths

URL = "https://data.illinois.gov/resource/pzzh-kp68.json"
WHERE = "description in('LICENSED DENTIST','LICENSED SPECIALIST IN DENTISTRY','LICENSED VETERINARIAN')"
NOT_ACTIVE = {"NOT RENEWED", "INACTIVE", "DECEASED", "RELINQUISH", "VOLUNTARY SURRENDER", "EXPIRED", "INOPERATIVE", "REVOKED"}
# words in a listing name that are not part of a person's name
NOISE = set("dr doctor dds dmd dvm md pc ltd llc inc dental dentistry dentist family animal veterinary vet clinic hospital office practice "
            "associates group center centre care orthodontics orthodontist the of and a an sr jr ii iii iv ddm pllc sc ms phd".split())


def path():
    return paths.ensure(paths.RAW / "idfpr") / "il_licenses.parquet"


def fetch(force: bool = False) -> None:
    out = path()
    if out.exists() and not force:
        print(f"  {out.name} already downloaded ({out.stat().st_size // 1024} KB)")
        return
    rows, off = [], 0
    while True:
        b = httpx.get(URL, params={"$where": WHERE, "$limit": 50000, "$offset": off, "$order": "license_number"}, timeout=180).json()
        rows += b
        off += len(b)
        if len(b) < 50000:
            break
    pl.DataFrame(rows).write_parquet(out)
    dates.record("il_licenses", "IL")
    print(f"  {len(rows)} Illinois license records saved")


def _toks(s: str) -> list[str]:
    return re.findall(r"[a-z]+", (s or "").lower().replace(".", ""))


def load() -> dict:
    """(first, last) -> license records, Illinois addresses only."""
    if not path().exists():
        return {}
    idx = defaultdict(list)
    for r in pl.read_parquet(path()).filter(pl.col("state") == "IL").iter_rows(named=True):
        f, l = _toks(r["first_name"]), _toks(r["last_name"])
        if f and l:
            idx[(f[0], l[-1])].append(r)
    return idx


def _date(s: str | None):
    try:
        return datetime.strptime(s or "", "%m/%d/%Y")
    except ValueError:
        return None


def lapsed_note(row: dict, idx: dict) -> str:
    """'' unless the listing is named after one person whose Illinois license (same city or ZIP) is no longer active."""
    if not idx or row["state"] != "IL" or row["industry"] not in ("dentist", "veterinarian"):
        return ""
    t = [x for x in _toks(row["name"]) if x not in NOISE and len(x) > 1]
    if not 2 <= len(t) <= 3:
        return ""
    hits = []
    for a in t:
        for b in t:
            if a != b:
                hits += idx.get((a, b), [])
    zip5, city = (row["zip"] or "")[:5], (row["city"] or "").lower()
    hits = [h for h in hits if (h["zip"] or "")[:5] == zip5 or (h["city"] or "").lower() == city]
    if not hits or any(h["license_status"] not in NOT_ACTIVE for h in hits):  # any active, probation or suspended record: still practicing
        return ""
    h = max(hits, key=lambda h: _date(h["expiration_date"]) or datetime.min)
    when = _date(h["expiration_date"])
    status = h["license_status"].lower()
    name = f"{h['first_name'].title()} {h['last_name'].title()}"
    return (f"Listed under {name}, whose Illinois license is {status}" + (f" (expired {when:%B %Y})" if when else "")
            + ". The practice may have been sold, moved or closed.")


def address_index(region_id: str, idx: dict) -> dict:
    """street key -> (individual dentist NPIs at that address, how many matched an Illinois license, how many of those are active)."""
    from . import nppes

    f = paths.SHARED / f"nppes_{region_id}_dental.parquet"
    if not f.exists() or not idx:
        return {}
    out = {}
    for r in pl.read_parquet(f).filter(pl.col("entity") == "1").iter_rows(named=True):
        key = nppes.street_key(r["address"] or "", r["zip"] or "")
        fn, ln = _toks(r["first_name"]), _toks(r["last_name"])
        n, m, a = out.get(key, (0, 0, 0))
        n += 1
        hits = [h for h in idx.get((fn[0], ln[-1]), [])
                if (h["zip"] or "")[:5] == (r["zip"] or "")[:5] or (h["city"] or "").lower() == (r["city"] or "").lower()] if fn and ln else []
        if hits:
            m += 1
            a += any(h["license_status"] not in NOT_ACTIVE for h in hits)
        out[key] = (n, m, a)
    return out


def address_note(row: dict, addr_idx: dict) -> str:
    """A small practice whose registry dentists, found at its street address, all have lapsed Illinois licenses."""
    from . import nppes

    if not addr_idx or row["industry"] != "dentist" or row["status"] in ("pe", "possible_pe", "corporate"):
        return ""
    n, m, a = addr_idx.get(nppes.street_key(row["address"] or "", row["zip"] or ""), (0, 0, 0))
    if n and n <= 2 and m >= 1 and a == 0:
        return (f"The national provider registry lists {n} dentist{'s' if n > 1 else ''} at this address, and the Illinois license"
                f"{'s of those we could match have' if m > 1 else ' of the one we could match has'} lapsed. The practice may have been sold, moved or closed.")
    return ""
