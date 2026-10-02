"""Staged Parquet -> static JSON for the website (data/out/data/).

  facilities.json  every facility; owners carry an entity slug `e` so the site can link them
  owners.json      one entry per owner/operator ("entity"): how many facilities it has in each
                   industry and ownership status, and which ones
  meta.json        industries (with counts), statuses, region view, build date
"""

import json
import re
from datetime import date

import polars as pl
import yaml

from . import paths
from .classify import STATUSES
from .region import Region, industries

LABELS = {
    "pe": "Private equity-backed", "possible_pe": "Possible PE (review)", "corporate": "Corporate chain",
    "independent": "Independent", "nonprofit": "Nonprofit / government", "unknown": "Ownership not yet checked",
}
COLUMNS = ["id", "industry", "name", "address", "city", "zip", "phone", "lat", "lon", "geo_precision", "status",
           "parent", "pe_sponsor", "evidence", "profit_status", "size", "size_unit", "rating", "chain",
           "chain_size", "owners", "website", "confidence"]
# Words that describe what a company does, not who it is. The brand is what comes before them:
# "Aliya Healthcare" -> "aliya", so "Aliya Ec Holdings LLC" is clearly part of the same family.
GENERIC = set("""healthcare health care senior living group management mgmt operations operating operator services service
network partners rehab rehabilitation nursing center centers home homes facility facilities investments investment
properties property realty capital ec opco propco holdings holding of the and""".split())
SUFFIX = re.compile(r"\b(inc|llc|l l c|lp|l p|llp|ltd|corp|corporation|co|company|the|holdings?)\b")


def slug(name: str) -> str:
    """Stable id for an owner so "US Renal Care, Inc." and "US Renal Care" are one entity."""
    s = re.sub(r"[^a-z0-9 ]", " ", name.lower())
    s = SUFFIX.sub(" ", s)
    return "-".join(s.split())


def pretty(name: str) -> str:
    """CMS gives ALL CAPS; title-case it but keep legal suffixes upper."""
    if name != name.upper():
        return name
    t = name.title()
    return re.sub(r"\b(Llc|Lp|Llp|Lllp|Inc|Ii|Iii|Iv|Snf|Opco|Propco|Hc|Usa|Us)\b", lambda m: m.group(1).upper(), t)


def run(region: Region) -> None:
    df = pl.read_parquet(region.staged / "facilities.parquet")
    placed = df.filter(pl.col("lat").is_not_null())
    out = paths.ensure(paths.OUT / "data")

    firms = yaml.safe_load((paths.CONFIG / "pe_firms.yaml").read_text())["firms"]
    firm_by_slug = {slug(f["parent"]): f for f in firms}

    rows = [dict(zip(COLUMNS, row)) for row in placed.select(COLUMNS).iter_rows()]
    entities: dict[str, dict] = {}

    def entity(name: str, kind: str, r: dict, role: str | None = None) -> str:
        e = slug(name)
        if not e:
            return ""
        ent = entities.setdefault(e, {"name": pretty(name), "kind": kind, "industries": {}, "statuses": {}, "ids": [], "national": None})
        if r["id"] not in ent["ids"]:
            ent["ids"].append(r["id"])
            ent["industries"][r["industry"]] = ent["industries"].get(r["industry"], 0) + 1
            ent["statuses"][r["status"]] = ent["statuses"].get(r["status"], 0) + 1
        if kind == "chain" and r.get("chain_size"):
            ent["national"] = max(ent["national"] or 0, r["chain_size"])
        return e

    for r in rows:
        r["lat"], r["lon"] = round(r["lat"], 5), round(r["lon"], 5)
        owners = []
        for o in r["owners"]:
            owners.append({"n": pretty(o["name"]), "e": entity(o["name"], "owner", r), "role": o["role"], "pct": o["pct"], "since": o["since"]})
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
    entities = {e: v for e, v in entities.items() if e in keep}

    (out / "facilities.json").write_text(json.dumps(rows, separators=(",", ":")))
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
    meta = {
        "region": {"id": region.id, "name": region.name, "view": list(region.view)},
        "built": date.today().isoformat(), "industries": inds,
        "statuses": [{"id": s, "label": LABELS[s]} for s in STATUSES],
        "unplaced": df.height - placed.height,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    print(f"wrote {len(rows)} facilities, {len(entities)} owner/operator entities ({df.height - placed.height} unplaced) to {out}")
