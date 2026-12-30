"""The date behind every entry (lab rule 38): when each source was copied, and when a chain was reviewed.

config/source_dates.json holds the source dates. A download step calls record() when it really copies something; a
cached file keeps its earlier date. Nothing here reads a file's modification time (`pull` resets those) or uses the
build date. block() is the `dates` part of meta.json; web/app.js works out each entry's date from it. `pipeline dates`
adds that part to data already built, without rebuilding the big files."""

import json
from datetime import date

import polars as pl
import yaml

from . import paths
from .names import slug


def _file():
    return paths.CONFIG / "source_dates.json"


def record(source: str, where: str, as_of: str | None = None) -> None:
    """`source` was copied today for `where` (a state, or US). as_of: the date the source gives its own file."""
    book = json.loads(_file().read_text())
    s = book["sources"].setdefault(source, {"as_of": None, "copied": {}})
    s["as_of"] = as_of
    s["copied"][where] = date.today().isoformat()
    _file().write_text(json.dumps(book, indent=1, ensure_ascii=False) + "\n")


def _snapshot(stamp: str) -> str:
    """The Internet Archive's 20240102030405 -> 2024-01-02; '' when the archive gave no date."""
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}" if len(stamp) == 14 and stamp.isdigit() else ""


def _web(regions, columns: list[str]):
    for r in regions:
        f = r.staged / "web_signals.parquet"
        if f.exists() and set(columns) <= set(pl.read_parquet_schema(f)):
            yield from pl.read_parquet(f, columns=columns).iter_rows()


def read_dates(regions) -> dict[str, str]:
    """place id -> the day its website was read, for sites read since the scraper started noting it."""
    return {i: d for i, d in _web(regions, ["id", "read_on"]) if d}


def block(regions) -> dict:
    firms = yaml.safe_load((paths.CONFIG / "pe_firms.yaml").read_text())["firms"]
    return {
        "sources": json.loads(_file().read_text())["sources"],
        # Every known chain (listed twice: the first entry counts): the day a person reviewed it, or null (shown as not reviewed yet).
        "chains": {slug(f["parent"]): {"name": f["parent"], "reviewed": ((f.get("review") or {}).get("date") if f.get("reviewed") else None)} for f in reversed(firms)},
        # Places whose website was read from an Internet Archive copy: the day that copy was saved.
        "archived": {i: _snapshot(w) for i, w in _web(regions, ["id", "wayback"]) if w},
    }


def run() -> None:
    """Refresh only the dates in a meta.json already built. `built` and `version` stay: no other file changes."""
    from .build import regions_built

    path = paths.OUT / "data" / "meta.json"
    meta = json.loads(path.read_text())
    meta["dates"] = block(regions_built())
    path.write_text(json.dumps(meta, indent=1))
    print(f"  dates of {len(meta['dates']['sources'])} sources and {len(meta['dates']['chains'])} chains written to {path}")
