import json
from datetime import date

import polars as pl

from . import paths
from .names import slug


def record(source: str, where: str, as_of: str | None = None) -> None:
    f = paths.CONFIG / "source_dates.json"
    book = json.loads(f.read_text())
    s = book["sources"].setdefault(source, {"as_of": None, "copied": {}})
    s["as_of"], s["copied"][where] = as_of, date.today().isoformat()
    f.write_text(json.dumps(book, indent=1, ensure_ascii=False) + "\n")


def _snapshot(stamp: str) -> str:
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}" if len(stamp) == 14 and stamp.isdigit() else ""


def _web(regions, columns: list[str]):
    for r in regions:
        f = r.staged / "web_signals.parquet"
        if f.exists() and set(columns) <= set(pl.read_parquet_schema(f)):
            yield from pl.read_parquet(f, columns=columns).iter_rows()


def read_dates(regions) -> dict[str, str]:
    return {i: d for i, d in _web(regions, ["id", "read_on"]) if d}


def block(regions) -> dict:
    firms = paths.cfg("pe_firms.yaml")["firms"]
    return {
        "sources": json.loads((paths.CONFIG / "source_dates.json").read_text())["sources"],
        # First entry wins when a chain is listed twice, matching classify.py.
        "chains": {slug(f["parent"]): {"name": f["parent"], "reviewed": (f.get("review") or {}).get("date") if f.get("reviewed") else None} for f in reversed(firms)},
        "archived": {i: _snapshot(w) for i, w in _web(regions, ["id", "wayback"]) if w},
    }


def run() -> None:
    from .build import regions_built

    path = paths.OUT / "data" / "meta.json"
    meta = json.loads(path.read_text())
    meta["dates"] = block(regions_built())
    path.write_text(json.dumps(meta, indent=1))
    print(f"  dates of {len(meta['dates']['sources'])} sources and {len(meta['dates']['chains'])} chains written to {path}")
