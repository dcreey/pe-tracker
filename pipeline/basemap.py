"""Self-hosted base map: vector map tiles, fonts and icons for the website.

  out/_basemap_full/usa.pmtiles          map tiles for the loaded states (Protomaps build of OpenStreetMap), not published
  out/_basemap/tiles/usa-{tag}-{nn}.bin  that archive cut into 128 MB pieces, which are published
  out/_basemap/usa.json                  build info and the list of pieces, read by the site
  out/_basemap/assets/fonts/...          glyphs for map labels (Protomaps basemaps-assets)
  out/_basemap/assets/sprites/...        map icons

The site reads the archive's byte ranges straight from the site bucket with HTTP range requests, so there is
no tile server and no third-party map service, and a visitor's browser only downloads the tiles it actually
renders however large the archive is. It is published in pieces because CDNs only cache files up to a size
(512 MB on Cloudflare's free plan; see MAX_FILE in storage.py): web/app.js maps each byte range onto the
pieces. {tag} changes with the archive's content, so a cache never mixes pieces from two builds and the
pieces can be cached forever. The previous build's pieces are kept too, for pages still open on it. Tiles don't need rebuilding with every data run; `--force` refreshes
them (monthly is plenty). The extent follows the loaded facilities (meta.json `bounds`), so adding a
state means rerunning this step.
"""

import datetime
import hashlib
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
CHUNK = 128 * 1024 * 1024  # piece size: at most storage.MAX_FILE, and a cache miss fetches at most this much


def latest_build(client: httpx.Client) -> str:
    for days in range(10):
        day = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%Y%m%d")
        if client.head(PLANET.format(date=day)).status_code == 200:
            return day
    raise SystemExit("no Protomaps planet build found in the last 10 days")


def split(tiles, out, info: dict, previous: list[str]) -> dict:
    """Cut the archive into CHUNK-sized pieces named by its content. Keeps the `previous` build's pieces
    (pages still open on it) and drops older ones."""
    digest = hashlib.sha256()
    with tiles.open("rb") as f:
        for block in iter(lambda: f.read(1 << 24), b""):
            digest.update(block)
    tag = digest.hexdigest()[:12]
    size = tiles.stat().st_size
    parts = [f"tiles/usa-{tag}-{i:02d}.bin" for i in range((size + CHUNK - 1) // CHUNK)]
    paths.ensure(out / "tiles")
    with tiles.open("rb") as f:
        for name in parts:
            data = f.read(CHUNK)
            dest = out / name
            if not (dest.exists() and dest.stat().st_size == len(data)):
                tmp = dest.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(dest)
    keep = set(parts) | set(previous)
    for old in out.glob("tiles/usa-*.bin"):
        if old.relative_to(out).as_posix() not in keep:
            old.unlink()
    return {**info, "size": size, "chunk": CHUNK, "parts": parts}


def run(force: bool = False) -> None:
    out = paths.ensure(paths.OUT / "_basemap")
    full = paths.ensure(paths.OUT / "_basemap_full")
    tiles = full / "usa.pmtiles"  # a local file, never published, so it may be any size
    for name in ("usa.pmtiles", "region.geojson"):  # earlier layout: the archive was published whole
        if (out / name).exists() and not (full / name).exists():
            (out / name).replace(full / name)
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
    manifest = out / "usa.json"
    info = json.loads(manifest.read_text()) if manifest.exists() else {}
    stale = bool(info) and info.get("bbox") != bbox  # a state was added
    with httpx.Client(follow_redirects=True, timeout=120) as client:
        if force or stale or not tiles.exists():
            build = latest_build(client)
            pmtiles = shutil.which("pmtiles")
            if not pmtiles:
                raise SystemExit("pmtiles CLI not found; run inside `mise exec --`")
            tmp = tiles.with_suffix(".tmp.pmtiles")
            region_file = full / "region.geojson"
            region_file.write_text(json.dumps(region))
            subprocess.run([pmtiles, "extract", PLANET.format(date=build), str(tmp),
                            f"--region={region_file}", f"--maxzoom={MAX_ZOOM}"], check=True)
            tmp.replace(tiles)
            info = {"planet_build": build, "bbox": bbox, "maxzoom": MAX_ZOOM}
        if force or not all(p.startswith("tiles/") and (out / p).exists() for p in info.get("parts") or [""]):
            previous = [p for p in info.get("parts", []) if p.startswith("tiles/")]
            info = split(tiles, out, {k: info.get(k) for k in ("planet_build", "bbox", "maxzoom")}, previous)
            manifest.write_text(json.dumps(info))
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
    print(f"basemap: {tiles.name} {tiles.stat().st_size / 1e6:,.0f} MB in {len(info['parts'])} pieces, "
          f"assets and tiles {size / 1e6:,.0f} MB -> {out}")
