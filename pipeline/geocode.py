import csv
import io
import math
import zipfile

import httpx
import polars as pl

from . import paths
from .region import Region

BATCH_URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
GAZETTEER = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_zcta_national.zip"
BATCH = 1000
CACHE_SCHEMA = {"key": pl.String, "lat": pl.Float64, "lon": pl.Float64}


def miles(la0: float, lo0: float, la1: float, lo1: float) -> float:
    r = math.pi / 180
    h = math.sin((la1 - la0) * r / 2) ** 2 + math.cos(la0 * r) * math.cos(la1 * r) * math.sin((lo1 - lo0) * r / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def _key(r: dict) -> str:
    return f"{r['address']}|{r['city']}|{r['state']}|{r['zip']}".upper()


def _batch(client: httpx.Client, rows: list[tuple[str, str, str, str, str]]) -> dict[str, tuple[float, float]]:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    r = client.post(BATCH_URL, data={"benchmark": "Public_AR_Current"},
                    files={"addressFile": ("addresses.csv", buf.getvalue(), "text/csv")})
    r.raise_for_status()
    return {rec[0]: tuple(map(float, rec[5].split(",")[::-1])) for rec in csv.reader(io.StringIO(r.text))
            if len(rec) >= 6 and rec[2] == "Match" and rec[5]}


def zip_centroids() -> dict[str, tuple[float, float]]:
    cache = paths.ensure(paths.SHARED) / "zcta.parquet"
    if not cache.exists():
        r = httpx.get(GAZETTEER, timeout=120, follow_redirects=True).raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            text = z.read(z.namelist()[0]).decode("utf-8")
        recs = [{"zip": row["GEOID"].strip(), "lat": float(row["INTPTLAT"]), "lon": float(row["INTPTLONG"])}
                for row in ({k.strip(): v for k, v in rec.items()} for rec in csv.DictReader(io.StringIO(text), delimiter="\t"))]
        pl.DataFrame(recs).write_parquet(cache)
    return {z: (la, lo) for z, la, lo in pl.read_parquet(cache).iter_rows()}


def run(region: Region) -> None:
    path = region.staged / "facilities.parquet"
    df = pl.read_parquet(path).drop("geo_precision", strict=False)
    cache_path = paths.ensure(paths.SHARED) / "geocode_cache.parquet"
    known = {k: (la, lo) for k, la, lo in pl.read_parquet(cache_path).iter_rows()} if cache_path.exists() else {}

    todo = {}
    for r in df.iter_rows(named=True):
        if r["lat"] is None and (k := _key(r)) not in known:
            todo.setdefault(k, (r["address"], r["city"], r["state"], r["zip"]))
    print(f"  {len(todo)} addresses to geocode ({len(known)} cached)", flush=True)

    keys = list(todo)
    with httpx.Client(timeout=300) as client:
        for i in range(0, len(keys), BATCH):
            chunk = keys[i : i + BATCH]
            found = _batch(client, [(str(j), *todo[k]) for j, k in enumerate(chunk)])
            for j, k in enumerate(chunk):
                known[k] = found.get(str(j), (None, None))  # cache misses to avoid retrying
            print(f"    batch {i // BATCH + 1}: {len(found)}/{len(chunk)} matched", flush=True)
    pl.DataFrame([(k, la, lo) for k, (la, lo) in known.items()], schema=CACHE_SCHEMA, orient="row").write_parquet(cache_path)

    centroids, placed = zip_centroids(), []
    for r in df.iter_rows(named=True):
        la, lo = (r["lat"], r["lon"]) if r["lat"] is not None else known.get(_key(r), (None, None))
        if la is not None:
            placed.append((la, lo, "address"))
        else:
            la, lo = centroids.get(r["zip"], (None, None))
            placed.append((la, lo, "zip" if la is not None else None))
    lat, lon, prec = zip(*placed) if placed else ([], [], [])
    df = df.drop("lat", "lon").with_columns(pl.Series("lat", lat, pl.Float64), pl.Series("lon", lon, pl.Float64), pl.Series("geo_precision", prec, pl.String))
    df.write_parquet(path)
    print(f"  geocoded: {df.filter(pl.col('geo_precision') == 'address').height} at street level, "
          f"{df.filter(pl.col('geo_precision') == 'zip').height} at ZIP centroid, {df.filter(pl.col('lat').is_null()).height} unplaced")
