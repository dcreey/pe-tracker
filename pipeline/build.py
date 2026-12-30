"""Staged Parquet -> static JSON for the website (data/out/data/).

  overview.json    one entry per 3-digit ZIP prefix: its center, bounds and facility counts by industry /
                   status / closed / state. The zoomed-out map is drawn from this alone.
  z3/{zip3}.json   the full facility rows for one ZIP prefix, fetched only for the area on screen
                   (owners carry an entity slug `e` so the site can link them)
  owners.json      one entry per owner/operator ("entity"): how many facilities it has in each
                   industry and ownership status, and which ones
  meta.json        industries (with counts), statuses, region view, build date, and the dates behind every entry (dates.py)
"""

import json
import math
from datetime import date, datetime

import polars as pl
import yaml

from . import dates, paths
from .classify import STATUSES
from .geocode import zip_centroids
from .names import pretty, slug
from .region import Region, industries

LABELS = {
    "pe": "Private equity-backed", "possible_pe": "Possible PE (review)", "possible_parent": "Possible chain or outside owner (review)",
    "local_group": "Local group (one city or area)", "corporate": "Corporate chain", "employee_owned": "Employee-owned (ESOP)",
    "independent": "Independent", "nonprofit": "Nonprofit / government", "unknown": "Ownership not yet checked",
}
COLUMNS = ["id", "industry", "name", "address", "city", "state", "zip", "phone", "lat", "lon", "geo_precision", "status",
           "parent", "pe_sponsor", "evidence", "profit_status", "size", "size_unit", "rating", "chain",
           "chain_size", "owners", "website", "confidence", "place_confidence", "change_note", "review_lead", "website_source", "closure_note", "site_note"]
# Words that describe what a company does, not who it is. The brand is what comes before them:
# "Aliya Healthcare" -> "aliya", so "Aliya Ec Holdings LLC" is clearly part of the same family.
GENERIC = set("""healthcare health care senior living group management mgmt operations operating operator services service
network partners rehab rehabilitation nursing center centers home homes facility facilities investments investment
properties property realty capital ec opco propco holdings holding of the and""".split())
BASIS = {"domain": "a website", "ao": "one registry signer", "npiparent": "a registry parent organization",
         "cand": "a company named on their legal pages", "ep": "a registry messaging domain", "affil": "a registry affiliation"}


def _miles(la0, lo0, la1, lo1) -> float:
    r = math.pi / 180
    h = math.sin((la1 - la0) * r / 2) ** 2 + math.cos(la0 * r) * math.cos(la1 * r) * math.sin((lo1 - lo0) * r / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def relabel_local_groups(df: pl.DataFrame) -> pl.DataFrame:
    """Split "possible chain or outside owner" in two. A group (places sharing a website, registry parent, signer
    or named company; see group_key) whose open locations all sit in one city, or within local_group_max_miles of
    each other, is a LOCAL GROUP; wider ones stay possible chains. Footprints are measured across every loaded
    state. Only the possible-chain bucket is relabeled: known chains and PE-linked entries are outside owners."""
    max_miles = yaml.safe_load((paths.CONFIG / "grouping.yaml").read_text())["local_group_max_miles"]
    if "group_key" not in df.columns:
        return df
    live = df.filter((pl.col("group_key").fill_null("") != "") & (pl.col("closure_note").fill_null("") == "") & pl.col("lat").is_not_null())
    local: dict[str, tuple[int, str, float]] = {}
    for key, n, cities, city, la0, la1, lo0, lo1 in live.group_by("group_key").agg(
            pl.len().alias("n"), pl.col("city").str.to_lowercase().n_unique().alias("ncities"), pl.col("city").first().alias("city0"),
            pl.col("lat").min().alias("a"), pl.col("lat").max().alias("b"), pl.col("lon").min().alias("c"), pl.col("lon").max().alias("d")).iter_rows():
        span = _miles(la0, lo0, la1, lo1)
        if n >= 2 and (cities == 1 or span <= max_miles):
            local[key] = (n, city if cities == 1 else "", span)
    if not local:
        return df
    out_status, out_evidence = [], []
    for key, status, evidence, closed in df.select("group_key", "status", "evidence", "closure_note").iter_rows():
        if status == "possible_parent" and key in local and not closed:  # closed places aren't in the footprint, so leave them alone
            n, city, span = local[key]
            where = f"in {city.title()}" if city else f"within about {max(1, round(span))} miles of each other"
            out_status.append("local_group")
            out_evidence.append(f"{n} locations that share {BASIS.get(key.split(':', 1)[0], 'a group')} are all {where}: a local group, with no sign of an outside owner. ({evidence})")
        else:
            out_status.append(status)
            out_evidence.append(evidence)
    print(f"  local groups: {sum(1 for a, b in zip(out_status, df['status']) if a != b)} places in {len(local)} groups")
    return df.with_columns(pl.Series("status", out_status), pl.Series("evidence", out_evidence))


def regions_built() -> list[Region]:
    """Every region config whose staged facilities have been classified (so a state is added by running its steps)."""
    out = []
    for cfg in sorted((paths.CONFIG / "regions").glob("*.yaml")):
        r = Region.load(cfg.stem)
        f = r.staged / "facilities.parquet"
        if f.exists() and "status" in pl.read_parquet_schema(f):
            out.append(r)
    return out


def run(region: Region | None = None) -> None:
    """Union of every classified region into one dataset (owners and chains span states)."""
    regions = regions_built()
    df = pl.concat([pl.read_parquet(r.staged / "facilities.parquet") for r in regions], how="diagonal")
    df = relabel_local_groups(df)
    placed = df.filter(pl.col("lat").is_not_null())
    out = paths.ensure(paths.OUT / "data")

    firms = yaml.safe_load((paths.CONFIG / "pe_firms.yaml").read_text())["firms"]
    firm_by_slug = {slug(f["parent"]): f for f in reversed(firms)}  # a chain listed twice: the first entry counts, as in classify

    rows = [dict(zip(COLUMNS, row)) for row in placed.select(COLUMNS).iter_rows()]
    read_on = dates.read_dates(regions)
    entities: dict[str, dict] = {}
    nat = {}  # slug -> {industry: facilities nationwide}, from the PECOS owner files
    for i, k, n in pl.read_parquet(paths.SHARED / "owner_national.parquet").iter_rows():
        nat.setdefault(k, {})[i] = n

    def entity(name: str, kind: str, r: dict, role: str | None = None) -> str:
        e = slug(name)
        if not e:
            return ""
        ent = entities.setdefault(e, {"name": pretty(name), "kind": kind, "industries": {}, "statuses": {}, "ids": [], "national": None, "flags": [], "nat": nat.get(e, {})})
        if r["closure_note"]:  # a place that may have closed doesn't count toward an owner's footprint
            return e
        if r["id"] not in ent["ids"]:
            ent["ids"].append(r["id"])
            ent["industries"][r["industry"]] = ent["industries"].get(r["industry"], 0) + 1
            ent["statuses"][r["status"]] = ent["statuses"].get(r["status"], 0) + 1
        if kind == "chain" and r.get("chain_size"):
            ent["national"] = max(ent["national"] or 0, r["chain_size"])
        return e

    for r in rows:
        r["lat"], r["lon"] = round(r["lat"], 5), round(r["lon"], 5)
        if r["id"] in read_on:
            r["read_on"] = read_on[r["id"]]
        owners = []
        for o in r["owners"]:
            e = entity(o["name"], "owner", r)
            for f in o["flags"] or []:
                if e and f not in entities[e]["flags"]:
                    entities[e]["flags"].append(f)
            owners.append({"n": pretty(o["name"]), "e": e, "role": o["role"], "pct": o["pct"], "since": o["since"]})
        r["owners"] = owners
        # Chain/operator (CMS chain, Overture brand, or a parent found by the classifier).
        parent = r["parent"] or r["chain"]
        r["parent_e"] = entity(parent, "chain", r) if parent else ""
        r.pop("chain_size", None)
        r.pop("pe_sponsor", None) if not r["pe_sponsor"] else None

    for e, ent in entities.items():
        f = firm_by_slug.get(e)
        if f and f.get("sponsor"):
            ent["sponsor"] = {"name": f["sponsor"], "reviewed": bool(f.get("reviewed"))}
        if f and f.get("review") and f.get("reviewed"):
            ent["review"] = f["review"]
        ent["total"] = len(ent["ids"])
    # Parent -> child: an owner entity is a child of a chain when it carries the chain's brand
    # AND at least half of the facilities it appears on are also the chain's (CMS sometimes
    # labels a few of a family's facilities with a different brand). Both must hold, so an
    # unrelated company that merely shares a word is never folded in.
    chains = sorted((e for e, v in entities.items() if v["kind"] == "chain" and v["total"] >= 2), key=lambda e: -entities[e]["total"])
    for e, ent in entities.items():
        if ent["kind"] != "owner":
            continue
        toks = e.split("-")
        for c in chains:
            brand = []
            for t in c.split("-"):
                if t in GENERIC:
                    break
                brand.append(t)
            if (c != e and brand and len("".join(brand)) >= 4 and toks[: len(brand)] == brand
                    and len(set(ent["ids"]) & set(entities[c]["ids"])) * 2 >= len(ent["ids"])):
                ent["parent"] = c
                entities[c].setdefault("children", []).append(e)
                break
    # A facility whose only link to a family is a child company (CMS gave no chain label, or a
    # different one) still lists the parent: it is added to the parent's facilities, and becomes
    # the facility's operator/parent when it has none.
    for r in rows:
        for o in r["owners"]:
            p = entities.get(o["e"], {}).get("parent") if o["e"] else None
            if not p:
                continue
            if not r["parent_e"]:
                r["parent_e"] = p
            pe_ = entities[p]
            if r["id"] not in pe_["ids"]:
                pe_["ids"].append(r["id"])
                pe_["industries"][r["industry"]] = pe_["industries"].get(r["industry"], 0) + 1
                pe_["statuses"][r["status"]] = pe_["statuses"].get(r["status"], 0) + 1
                pe_["total"] = len(pe_["ids"])
        for o in r["owners"]:
            o["via"] = bool(o["e"] and entities.get(o["e"], {}).get("parent") == r["parent_e"])
    # Drop entities that are just one facility's own name (a lone chain label adds nothing).
    for r in rows:
        if r["parent_e"] and entities[r["parent_e"]]["total"] < 2 and not entities[r["parent_e"]].get("sponsor"):
            if not entities[r["parent_e"]]["national"]:
                r["parent_e"] = ""
    keep = {r["parent_e"] for r in rows if r["parent_e"]} | {o["e"] for r in rows for o in r["owners"] if o["e"]}
    entities = {e: v for e, v in entities.items() if e in keep and v["total"] > 0}
    for r in rows:  # drop links to owners that only had closed places
        if r["parent_e"] and r["parent_e"] not in entities:
            r["parent_e"] = ""
        for o in r["owners"]:
            if o["e"] and o["e"] not in entities:
                o["e"] = ""

    # --- sharded by area (3-digit ZIP prefix), like healthcare-map ---
    for r in rows:
        r["z3"] = (r["zip"] or "")[:3] if len((r["zip"] or "")) >= 3 else "000"
    for f in out.glob("z3/*.json"):  # stale shards from an earlier build
        f.unlink()
    (out / "facilities.json").unlink(missing_ok=True)
    shards: dict[str, list[dict]] = {}
    for r in rows:
        shards.setdefault(r["z3"], []).append(r)
    paths.ensure(out / "z3")
    overview = {}
    for z3, rs in shards.items():
        (out / "z3" / f"{z3}.json").write_text(json.dumps(rs, separators=(",", ":")))
        counts: dict[tuple, int] = {}
        for r in rs:
            k = (r["industry"], r["status"], 1 if r["closure_note"] else 0, r["state"])
            counts[k] = counts.get(k, 0) + 1
        la, lo = [r["lat"] for r in rs], [r["lon"] for r in rs]
        overview[z3] = {"lat": round(sum(la) / len(la), 4), "lon": round(sum(lo) / len(lo), 4),
                        "b": [min(lo), min(la), max(lo), max(la)], "n": [[*k, n] for k, n in sorted(counts.items())]}
    (out / "overview.json").write_text(json.dumps(overview, separators=(",", ":")))
    # ZIP code centers for the ZIP filter: every ZIP whose center falls in (or just around) the loaded facilities,
    # so rural ZIPs with no clinic still resolve. [lat, lon] to 3 decimals (~100 m).
    lats, lons = [r["lat"] for r in rows], [r["lon"] for r in rows]
    pad = 0.3
    zips = {z: [round(la, 3), round(lo, 3)] for z, (la, lo) in zip_centroids().items()
            if min(lats) - pad <= la <= max(lats) + pad and min(lons) - pad <= lo <= max(lons) + pad}
    (out / "zips.json").write_text(json.dumps(zips, separators=(",", ":")))
    by_id = {r["id"]: r for r in rows}  # owners carry mini facility rows so their panel needs no area files
    for ent in entities.values():
        ent["facs"] = [[i, by_id[i]["name"], by_id[i]["industry"], by_id[i]["city"], by_id[i]["status"],
                        by_id[i]["lat"], by_id[i]["lon"], by_id[i]["z3"]] for i in ent["ids"] if i in by_id]
        del ent["ids"]
    (out / "owners.json").write_text(json.dumps(entities, separators=(",", ":")))

    counts = {(i, s): n for i, s, n in df.group_by("industry", "status").len().iter_rows()}
    inds = []
    for key, cfg in industries().items():
        entry = {"id": key, "label": cfg["label"], "group": cfg["group"], "status": cfg["status"],
                 "color": cfg.get("color"), "source": cfg["source"], "ownership_signal": cfg.get("ownership_signal")}
        if cfg["status"] == "active":
            entry["counts"] = {s: counts.get((key, s), 0) for s in STATUSES}
            entry["total"] = sum(entry["counts"].values())
        inds.append(entry)
    research = yaml.safe_load((paths.CONFIG / "research.yaml").read_text())["industries"]
    meta = {
        "research": research,
        "regions": [{"id": r.id, "name": r.name, "state": r.state, "view": list(r.view),
                    "bounds": [[min(x["lat"] for x in rows if x["state"] == r.state), min(x["lon"] for x in rows if x["state"] == r.state)],
                               [max(x["lat"] for x in rows if x["state"] == r.state), max(x["lon"] for x in rows if x["state"] == r.state)]]}
                   for r in regions],
        "built": date.today().isoformat(), "industries": inds,
        "version": datetime.now().strftime("%Y%m%d%H%M%S"),  # cache-buster: every other data file is requested with it
        "dates": dates.block(regions),
        "statuses": [{"id": s, "label": LABELS[s]} for s in STATUSES],
        "bounds": [[min(lats), min(lons)], [max(lats), max(lons)]],  # (south, west), (north, east): sizes the self-hosted basemap
        "unplaced": df.height - placed.height,
        "possibly_closed": placed.filter(pl.col("closure_note") != "").height,
        "excluded": dict(pl.concat([pl.read_parquet(r.staged / "excluded.parquet", columns=["excluded_reason"]) for r in regions if (r.staged / "excluded.parquet").exists()])
                         .group_by("excluded_reason").len().iter_rows()),
    }
    # The site cannot start without these; refuse to write (and later publish) a meta file missing any of them.
    missing = {"regions", "industries", "statuses", "version", "built", "bounds", "dates"} - meta.keys()
    assert not missing, f"meta.json is missing {sorted(missing)}"
    assert meta["industries"] and meta["statuses"] and meta["regions"], "meta.json has an empty industries/statuses/regions list"
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    print(f"wrote {len(rows)} facilities, {len(entities)} owner/operator entities ({df.height - placed.height} unplaced) to {out}")
