"""Staged Parquet -> static JSON for the website (data/out/data/).

  facilities.json  every facility, columnar-ish compact rows (one file; IL is a few thousand rows)
  meta.json        industries (with counts), statuses, region view, build date, data sources
"""

import json
from datetime import date

import polars as pl

from . import paths
from .classify import STATUSES
from .region import Region, industries

LABELS = {
    "pe": "Private equity-backed", "possible_pe": "Possible PE (review)", "corporate": "Corporate chain",
    "independent": "Independent", "nonprofit": "Nonprofit / government", "unknown": "Ownership not yet checked",
}
COLUMNS = ["id", "industry", "name", "address", "city", "zip", "phone", "lat", "lon", "geo_precision", "status",
           "parent", "pe_sponsor", "evidence", "profit_status", "size", "size_unit", "rating", "chain", "owners", "website", "confidence"]


def run(region: Region) -> None:
    df = pl.read_parquet(region.staged / "facilities.parquet")
    placed = df.filter(pl.col("lat").is_not_null())
    out = paths.ensure(paths.OUT / "data")
    rows = [dict(zip(COLUMNS, row)) for row in placed.select(COLUMNS).iter_rows()]
    for r in rows:
        r["lat"], r["lon"] = round(r["lat"], 5), round(r["lon"], 5)
    (out / "facilities.json").write_text(json.dumps(rows, separators=(",", ":")))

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
    print(f"wrote {len(rows)} facilities ({df.height - placed.height} unplaced) to {out}")
