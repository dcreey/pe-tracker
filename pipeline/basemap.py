"""Self-hosted base map: vector map tiles, fonts and icons for the website.

  out/_basemap/usa.pmtiles        map tiles for the loaded states (Protomaps build of OpenStreetMap)
  out/_basemap/assets/fonts/...   glyphs for map labels (Protomaps basemaps-assets)
  out/_basemap/assets/sprites/... map icons

The site reads the PMTiles file straight from the site bucket with HTTP range requests, so there is no
tile server and no third-party map service, and a visitor's browser only downloads the tiles it actually
renders however large the file is. Tiles don't need rebuilding with every data run; `--force` refreshes
them (monthly is plenty). The extent follows the loaded facilities (meta.json `bounds`), so adding a
state means rerunning this step.
"""

import datetime
import io
import json
import shutil
import subprocess
import tarfile

import httpx

from . import paths

PLANET = "https://build.protomaps.com/{date}.pmtiles"
ASSETS = "https://codeload.github.com/protomaps/basemaps-assets/tar.gz/refs/heads/main"
FONTS = ("Noto Sans Regular", "Noto Sans Medium", "Noto Sans Italic")
SPRITES = ("light", "dark")
MAX_ZOOM = 13  # the map overzooms vector tiles past this; each extra zoom level roughly doubles the size
MARGIN = (0.4, 0.3)  # degrees of longitude, latitude around the facilities


def latest_build(client: httpx.Client) -> str:
    for days in range(10):
        day = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%Y%m%d")
        if client.head(PLANET.format(date=day)).status_code == 200:
            return day
    raise SystemExit("no Protomaps planet build found in the last 10 days")


def run(force: bool = False) -> None:
    out = paths.ensure(paths.OUT / "_basemap")
    tiles = out / "usa.pmtiles"
    meta = json.loads((paths.OUT / "data" / "meta.json").read_text())  # written by build
    # One padded rectangle per loaded state, not one box around all of them: Illinois + Ohio's bounding box
    # would drag in all of Indiana and parts of six more states (about 4x the tiles).
    rects = []
    for r in meta["regions"]:
        (s, w), (n, e) = r["bounds"]
        w, s, e, n = w - MARGIN[0], s - MARGIN[1], e + MARGIN[0], n + MARGIN[1]
        rects.append([[[w, s], [e, s], [e, n], [w, n], [w, s]]])
    region = {"type": "Feature", "properties": {}, "geometry": {"type": "MultiPolygon", "coordinates": rects}}
    bbox = json.dumps(rects)  # recorded so a changed extent (a new state) triggers a rebuild
    info = out / "usa.json"
    stale = info.exists() and json.loads(info.read_text()).get("bbox") != bbox  # a state was added
    with httpx.Client(follow_redirects=True, timeout=120) as client:
        if force or stale or not tiles.exists():
            build = latest_build(client)
            pmtiles = shutil.which("pmtiles")
            if not pmtiles:
                raise SystemExit("pmtiles CLI not found; run inside `mise exec --`")
            tmp = tiles.with_suffix(".tmp.pmtiles")
            region_file = out / "region.geojson"
            region_file.write_text(json.dumps(region))
            subprocess.run([pmtiles, "extract", PLANET.format(date=build), str(tmp),
                            f"--region={region_file}", f"--maxzoom={MAX_ZOOM}"], check=True)
            tmp.replace(tiles)
            info.write_text(json.dumps({"planet_build": build, "bbox": bbox, "maxzoom": MAX_ZOOM}))
        assets = out / "assets"
        if force or not assets.exists():
            shutil.rmtree(assets, ignore_errors=True)
            data = client.get(ASSETS).raise_for_status().content
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                for m in tar.getmembers():
                    parts = m.name.split("/", 1)
                    if not m.isfile() or len(parts) < 2:
                        continue
                    rel = parts[1]  # drop "basemaps-assets-main/"
                    keep = (rel.startswith("fonts/") and rel.split("/")[1] in FONTS) or \
                           (rel.startswith("sprites/v4/") and rel.split("/")[-1].split(".")[0].split("@")[0] in SPRITES)
                    if keep:
                        dest = assets / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(tar.extractfile(m).read())

    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"basemap: {tiles.name} {tiles.stat().st_size / 1e6:,.0f} MB, assets and tiles {size / 1e6:,.0f} MB -> {out}")
