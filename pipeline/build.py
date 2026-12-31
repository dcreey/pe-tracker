import itertools
import json
from datetime import date, datetime

import polars as pl

from . import dates, paths
from .classify import STATUSES
from .geocode import miles, zip_centroids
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
GENERIC = set("""healthcare health care senior living group management mgmt operations operating operator services service
network partners rehab rehabilitation nursing center centers home homes facility facilities investments investment
properties property realty capital ec opco propco holdings holding of the and""".split())
BASIS = {"domain": "a website", "ao": "one registry signer", "npiparent": "a registry parent organization",
         "cand": "a company named on their legal pages", "ep": "a registry messaging domain", "affil": "a registry affiliation"}


def relabel_local_groups(df: pl.DataFrame) -> pl.DataFrame:
    if "group_key" not in df.columns:
        return df
    max_miles = paths.cfg("grouping.yaml")["local_group_max_miles"]
    live = df.filter((pl.col("group_key").fill_null("") != "") & (pl.col("closure_note").fill_null("") == "") & pl.col("lat").is_not_null())
    local: dict[str, tuple[int, str, float]] = {}
    for key, n, cities, city, la0, la1, lo0, lo1 in live.group_by("group_key").agg(
            pl.len().alias("n"), pl.col("city").str.to_lowercase().n_unique().alias("ncities"), pl.col("city").first().alias("city0"),
            pl.col("lat").min().alias("a"), pl.col("lat").max().alias("b"), pl.col("lon").min().alias("c"), pl.col("lon").max().alias("d")).iter_rows():
        span = miles(la0, lo0, la1, lo1)
        if n >= 2 and (cities == 1 or span <= max_miles):
            local[key] = (n, city if cities == 1 else "", span)
    if not local:
        return df
    out_status, out_evidence = [], []
    for key, status, evidence, closed in df.select("group_key", "status", "evidence", "closure_note").iter_rows():
        if status == "possible_parent" and key in local and not closed:
            n, city, span = local[key]
            where = f"in {city.title()}" if city else f"within about {max(1, round(span))} miles of each other"
            out_status.append("local_group")
            out_evidence.append(f"{n} locations that share {BASIS.get(key.split(':', 1)[0], 'a group')} are all {where}: a local group, with no sign of an outside owner. ({evidence})")
        else:
            out_status.append(status)
            out_evidence.append(evidence)
    print(f"  local groups: {sum(a != b for a, b in zip(out_status, df['status']))} places in {len(local)} groups")
    return df.with_columns(pl.Series("status", out_status), pl.Series("evidence", out_evidence))


def regions_built() -> list[Region]:
    return [r for cfg in sorted((paths.CONFIG / "regions").glob("*.yaml"))
            if (f := (r := Region.load(cfg.stem)).staged / "facilities.parquet").exists() and "status" in pl.read_parquet_schema(f)]


def _build_entities(rows: list[dict], firm_by_slug: dict, nat: dict, read_on: dict[str, str]) -> dict[str, dict]:
    entities: dict[str, dict] = {}

    def add_facility(ent: dict, r: dict) -> None:
        if r["id"] not in ent["ids"]:
            ent["ids"].append(r["id"])
            ent["industries"][r["industry"]] = ent["industries"].get(r["industry"], 0) + 1
            ent["statuses"][r["status"]] = ent["statuses"].get(r["status"], 0) + 1

    def entity(name: str, kind: str, r: dict) -> str:
        if not (e := slug(name)):
            return ""
        ent = entities.setdefault(e, {"name": pretty(name), "kind": kind, "industries": {}, "statuses": {}, "ids": [], "national": None, "flags": [], "nat": nat.get(e, {})})
        if r["closure_note"]:
            return e
        add_facility(ent, r)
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
            if e:
                entities[e]["flags"] += [f for f in (o["flags"] or []) if f not in entities[e]["flags"]]
            owners.append({"n": pretty(o["name"]), "e": e, "role": o["role"], "pct": o["pct"], "since": o["since"]})
        r["owners"] = owners
        parent = r["parent"] or r["chain"]
        r["parent_e"] = entity(parent, "chain", r) if parent else ""
        r.pop("chain_size", None)
        if not r["pe_sponsor"]:
            r.pop("pe_sponsor", None)

    for e, ent in entities.items():
        if f := firm_by_slug.get(e):
            if f.get("sponsor"):
                ent["sponsor"] = {"name": f["sponsor"], "reviewed": bool(f.get("reviewed"))}
            if f.get("review") and f.get("reviewed"):
                ent["review"] = f["review"]
        ent["total"] = len(ent["ids"])

    chains = sorted((e for e, v in entities.items() if v["kind"] == "chain" and v["total"] >= 2), key=lambda e: -entities[e]["total"])
    for e, ent in entities.items():
        if ent["kind"] != "owner":
            continue
        toks = e.split("-")
        for c in chains:
            brand = list(itertools.takewhile(lambda t: t not in GENERIC, c.split("-")))
            if (c != e and brand and len("".join(brand)) >= 4 and toks[:len(brand)] == brand
                    and len(set(ent["ids"]) & set(entities[c]["ids"])) * 2 >= len(ent["ids"])):
                ent["parent"] = c
                entities[c].setdefault("children", []).append(e)
                break

    for r in rows:
        for o in r["owners"]:
            if o["e"] and (p := entities.get(o["e"], {}).get("parent")):
                r["parent_e"] = r["parent_e"] or p
                add_facility(entities[p], r)
                entities[p]["total"] = len(entities[p]["ids"])
        for o in r["owners"]:
            o["via"] = bool(o["e"] and entities.get(o["e"], {}).get("parent") == r["parent_e"])

    for r in rows:
        p = r["parent_e"]
        if p and entities[p]["total"] < 2 and not entities[p].get("sponsor") and not entities[p]["national"]:
            r["parent_e"] = ""

    keep = {r["parent_e"] for r in rows if r["parent_e"]} | {o["e"] for r in rows for o in r["owners"] if o["e"]}
    entities = {e: v for e, v in entities.items() if e in keep and v["total"] > 0}
    for r in rows:
        if r["parent_e"] not in entities:
            r["parent_e"] = ""
        for o in r["owners"]:
            if o["e"] not in entities:
                o["e"] = ""
    return entities


def _write_shards(out, rows: list[dict]) -> None:
    for f in out.glob("z3/*.json"):
        f.unlink()
    (out / "facilities.json").unlink(missing_ok=True)
    shards: dict[str, list[dict]] = {}
    for r in rows:
        r["z3"] = (r["zip"] or "")[:3] if len(r["zip"] or "") >= 3 else "000"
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


def _write_meta(out, df: pl.DataFrame, placed: pl.DataFrame, rows: list[dict], regions: list[Region], bounds: list) -> None:
    counts = {(i, s): n for i, s, n in df.group_by("industry", "status").len().iter_rows()}
    inds = [{
        "id": key, "label": cfg["label"], "group": cfg["group"], "status": cfg["status"],
        "color": cfg.get("color"), "source": cfg["source"], "ownership_signal": cfg.get("ownership_signal"),
        **({"counts": (c := {s: counts.get((key, s), 0) for s in STATUSES}), "total": sum(c.values())} if cfg["status"] == "active" else {}),
    } for key, cfg in industries().items()]
    region_meta = []
    for r in regions:
        rlats, rlons = [x["lat"] for x in rows if x["state"] == r.state], [x["lon"] for x in rows if x["state"] == r.state]
        rb = [[min(rlats), min(rlons)], [max(rlats), max(rlons)]] if rlats else bounds
        region_meta.append({"id": r.id, "name": r.name, "state": r.state, "view": list(r.view), "bounds": rb})
    ex_dfs = [pl.read_parquet(r.staged / "excluded.parquet", columns=["excluded_reason"])
              for r in regions if (r.staged / "excluded.parquet").exists()]
    meta = {
        "research": paths.cfg("research.yaml")["industries"], "regions": region_meta, "built": date.today().isoformat(),
        "industries": inds, "version": datetime.now().strftime("%Y%m%d%H%M%S"), "dates": dates.block(regions),
        "statuses": [{"id": s, "label": LABELS[s]} for s in STATUSES], "bounds": bounds,
        "unplaced": df.height - placed.height, "possibly_closed": placed.filter(pl.col("closure_note") != "").height,
        "excluded": dict(pl.concat(ex_dfs).group_by("excluded_reason").len().iter_rows()) if ex_dfs else {},
    }
    assert meta["industries"] and meta["statuses"] and meta["regions"], "meta.json has an empty industries/statuses/regions list"
    (out / "meta.json").write_text(json.dumps(meta, indent=1))


def run(region: Region | None = None) -> None:
    regions = regions_built()
    df = relabel_local_groups(pl.concat([pl.read_parquet(r.staged / "facilities.parquet") for r in regions], how="diagonal"))
    placed, out = df.filter(pl.col("lat").is_not_null()), paths.ensure(paths.OUT / "data")
    firm_by_slug = {slug(f["parent"]): f for f in reversed(paths.cfg("pe_firms.yaml")["firms"])}
    rows = [dict(zip(COLUMNS, row)) for row in placed.select(COLUMNS).iter_rows()]
    nat: dict[str, dict[str, int]] = {}
    for i, k, n in pl.read_parquet(paths.SHARED / "owner_national.parquet").iter_rows():
        nat.setdefault(k, {})[i] = n

    entities = _build_entities(rows, firm_by_slug, nat, dates.read_dates(regions))
    _write_shards(out, rows)
    lats, lons = [r["lat"] for r in rows], [r["lon"] for r in rows]
    bounds, pad = [[min(lats), min(lons)], [max(lats), max(lons)]], 0.3
    zips = {z: [round(la, 3), round(lo, 3)] for z, (la, lo) in zip_centroids().items()
            if bounds[0][0] - pad <= la <= bounds[1][0] + pad and bounds[0][1] - pad <= lo <= bounds[1][1] + pad}
    (out / "zips.json").write_text(json.dumps(zips, separators=(",", ":")))

    by_id = {r["id"]: r for r in rows}
    for ent in entities.values():
        ent["facs"] = [[i, by_id[i]["name"], by_id[i]["industry"], by_id[i]["city"], by_id[i]["status"],
                        by_id[i]["lat"], by_id[i]["lon"], by_id[i]["z3"]] for i in ent["ids"] if i in by_id]
        del ent["ids"]
    (out / "owners.json").write_text(json.dumps(entities, separators=(",", ":")))
    _write_meta(out, df, placed, rows, regions, bounds)
    print(f"wrote {len(rows)} facilities, {len(entities)} owner/operator entities ({df.height - placed.height} unplaced) to {out}")
