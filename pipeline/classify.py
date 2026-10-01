"""Decide, per facility, who owns it.

status (the thing the site filters on):
  pe           a name matches a curated private-equity entry in config/pe_firms.yaml
  possible_pe  an owner or chain name looks like an investment vehicle (weak signal, review it)
  corporate    part of a multi-facility chain, no PE signal
  independent  no chain affiliation in the source
  nonprofit    nonprofit or government operator
  unknown      the source doesn't say (no ownership file joined for this industry yet)

Every row also gets `evidence`, the plain-language reason, so a classification is never opaque.
"""

import re

import polars as pl
import yaml

from . import paths
from .region import Region

STATUSES = ["pe", "possible_pe", "corporate", "independent", "nonprofit", "unknown"]
OWNERSHIP_ENRICHED = {"nursing_home", "dialysis"}  # industries where the source tells us chain/owner


def _load():
    cfg = yaml.safe_load((paths.CONFIG / "pe_firms.yaml").read_text())
    firms = [(re.compile(f["match"], re.I), f) for f in cfg["firms"]]
    weak = [re.compile(p, re.I) for p in cfg["investment_name_patterns"]]
    skip = [re.compile(p, re.I) for p in cfg["investment_name_exclusions"]]
    return firms, weak, skip


def classify_row(r: dict, firms, weak, skip) -> dict:
    names = [n for n in [r["chain"], *r["owners"]] if n]
    for rx, f in firms:
        hit = next((n for n in names if rx.search(n)), None)
        if hit:
            note = "" if f.get("reviewed") else " (unverified)"
            return {"status": "pe", "parent": f["parent"], "pe_sponsor": f["sponsor"],
                    "evidence": f"“{hit}” is owned by {f['sponsor']}{note}"}
    if r["profit_status"] in ("nonprofit", "government"):
        return {"status": "nonprofit", "parent": r["chain"] or None, "pe_sponsor": None,
                "evidence": f"Listed as {r['profit_status']} by CMS"}
    for n in names:
        if any(rx.search(n) for rx in weak) and not any(rx.search(n) for rx in skip):
            return {"status": "possible_pe", "parent": r["chain"] or n, "pe_sponsor": None,
                    "evidence": f"Owner “{n}” looks like an investment vehicle; not confirmed"}
    if r["industry"] not in OWNERSHIP_ENRICHED:
        return {"status": "unknown", "parent": None, "pe_sponsor": None,
                "evidence": "CMS lists this as for-profit; no ownership data joined yet"}
    if r["chain"]:
        return {"status": "corporate", "parent": r["chain"], "pe_sponsor": None,
                "evidence": f"Part of the {r['chain']} chain per CMS"}
    return {"status": "independent", "parent": None, "pe_sponsor": None,
            "evidence": "No chain affiliation in CMS data"}


def run(region: Region) -> None:
    path = region.staged / "facilities.parquet"
    df = pl.read_parquet(path)
    firms, weak, skip = _load()
    res = [classify_row(r, firms, weak, skip) for r in df.iter_rows(named=True)]
    keep = [c for c in df.columns if c not in ("status", "parent", "pe_sponsor", "evidence")]
    df = df.select(keep).hstack(pl.DataFrame(res, schema={"status": pl.String, "parent": pl.String, "pe_sponsor": pl.String, "evidence": pl.String}))
    df.write_parquet(path)
    print(df.group_by("industry", "status").len().sort("industry", "status"))
