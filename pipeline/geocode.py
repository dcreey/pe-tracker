"""Add lat/lon to staged facilities.

1. US Census batch geocoder (free, street-level) for every address, cached in
   staged/_shared/geocode_cache.parquet so reruns only geocode new addresses.
2. Anything unmatched falls back to its ZIP centroid (Census ZCTA gazetteer), flagged
   geo_precision = "zip" so the site can say the pin is approximate.
"""

import csv
import io
import zipfile

import httpx
import polars as pl

from . import paths
from .region import Region

BATCH_URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
GAZETTEER = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_zcta_national.zip"
BATCH = 1000
CACHE_SCHEMA = {"key": pl.String, "lat": pl.Float64, "lon": pl.Float64}


def _key(address: str, city: str, state: str, zip_: str) -> str:
    return f"{address}|{city}|{state}|{zip_}".upper()


def _batch(client: httpx.Client, rows: list[tuple[str, str, str, str, str]]) -> dict[str, tuple[float, float]]:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)  # id, street, city, state, zip
    r = client.post(BATCH_URL, data={"benchmark": "Public_AR_Current"},
                    files={"addressFile": ("addresses.csv", buf.getvalue(), "text/csv")})
    r.raise_for_status()
    found = {}
    for rec in csv.reader(io.StringIO(r.text)):
        if len(rec) >= 6 and rec[2] == "Match" and rec[5]:
            lon, lat = rec[5].split(",")
            found[rec[0]] = (float(lat), float(lon))
    return found


def zip_centroids() -> dict[str, tuple[float, float]]:
    cache = paths.ensure(paths.SHARED) / "zcta.parquet"
    if not cache.exists():
        r = httpx.get(GAZETTEER, timeout=120, follow_redirects=True)
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            text = z.read(z.namelist()[0]).decode("utf-8")
        rows = [{k.strip(): v.strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(text), delimiter="\t")]
        recs = [{"zip": r["GEOID"], "lat": float(r["INTPTLAT"]), "lon": float(r["INTPTLONG"])} for r in rows]
        pl.DataFrame(recs).write_parquet(cache)
    df = pl.read_parquet(cache)
    return {z: (la, lo) for z, la, lo in df.iter_rows()}


def run(region: Region) -> None:
    path = region.staged / "facilities.parquet"
    df = pl.read_parquet(path)
    if "geo_precision" in df.columns:
        df = df.drop("geo_precision")
    cache_path = paths.ensure(paths.SHARED) / "geocode_cache.parquet"
    cache = pl.read_parquet(cache_path) if cache_path.exists() else pl.DataFrame(schema=CACHE_SCHEMA)
    known = {k: (la, lo) for k, la, lo in cache.iter_rows()}

    todo = {}
    for r in df.iter_rows(named=True):
        if r["lat"] is not None:  # sources that ship coordinates (Overture) skip the geocoder
            continue
        k = _key(r["address"], r["city"], r["state"], r["zip"])
        if k not in known and k not in todo:
            todo[k] = (r["address"], r["city"], r["state"], r["zip"])
    print(f"  {len(todo)} addresses to geocode ({len(known)} cached)", flush=True)

    keys = list(todo)
    with httpx.Client(timeout=300) as client:
        for i in range(0, len(keys), BATCH):
            chunk = keys[i : i + BATCH]
            found = _batch(client, [(str(j), *todo[k]) for j, k in enumerate(chunk)])
            for j, k in enumerate(chunk):
                known[k] = found.get(str(j), (None, None))  # cache misses too, so they aren't retried
            print(f"    batch {i // BATCH + 1}: {len(found)}/{len(chunk)} matched", flush=True)
    pl.DataFrame([(k, la, lo) for k, (la, lo) in known.items()], schema=CACHE_SCHEMA, orient="row").write_parquet(cache_path)

    centroids = zip_centroids()
    lat, lon, prec = [], [], []
    for r in df.iter_rows(named=True):
        la, lo = r["lat"], r["lon"]
        if la is None:
            la, lo = known.get(_key(r["address"], r["city"], r["state"], r["zip"]), (None, None))
        p = "address"
        if la is None:
            la, lo = centroids.get(r["zip"], (None, None))
            p = "zip" if la is not None else None
        lat.append(la), lon.append(lo), prec.append(p)
    df = df.drop("lat", "lon").with_columns(pl.Series("lat", lat, pl.Float64), pl.Series("lon", lon, pl.Float64), pl.Series("geo_precision", prec, pl.String))
    df.write_parquet(path)
    n = df.filter(pl.col("geo_precision") == "address").height
    print(f"  geocoded: {n} at street level, {df.filter(pl.col('geo_precision') == 'zip').height} at ZIP centroid, "
          f"{df.filter(pl.col('lat').is_null()).height} unplaced")
