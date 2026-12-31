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
MAX_ZOOM = 13
MARGIN = (0.4, 0.3)
CHUNK = 128 * 1024 * 1024  # <= storage.MAX_FILE so CDNs cache every piece


def latest_build(client: httpx.Client) -> str:
    for days in range(10):
        day = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%Y%m%d")
        if client.head(PLANET.format(date=day)).status_code == 200:
            return day
    raise SystemExit("no Protomaps planet build found in the last 10 days")


def split(tiles, out, info: dict, previous: list[str]) -> dict:
    digest = hashlib.sha256()
    with tiles.open("rb") as f:
        for block in iter(lambda: f.read(1 << 24), b""):
            digest.update(block)
    tag, size = digest.hexdigest()[:12], tiles.stat().st_size
    parts = [f"tiles/usa-{tag}-{i:02d}.bin" for i in range((size + CHUNK - 1) // CHUNK)]
    paths.ensure(out / "tiles")
    with tiles.open("rb") as f:
        for name in parts:
            data, dest = f.read(CHUNK), out / name
            if not (dest.exists() and dest.stat().st_size == len(data)):
                tmp = dest.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(dest)
    keep = set(parts) | set(previous)  # keep previous build's pieces for already-open tabs
    for old in out.glob("tiles/usa-*.bin"):
        if old.relative_to(out).as_posix() not in keep:
            old.unlink()
    return {**info, "size": size, "chunk": CHUNK, "parts": parts}


def run(force: bool = False) -> None:
    out, full = paths.ensure(paths.OUT / "_basemap"), paths.ensure(paths.OUT / "_basemap_full")
    tiles = full / "usa.pmtiles"
    for name in ("usa.pmtiles", "region.geojson"):
        if (out / name).exists() and not (full / name).exists():
            (out / name).replace(full / name)
    meta = json.loads((paths.OUT / "data" / "meta.json").read_text())
    # One padded box per state avoids pulling in unrequested states between them.
    rects = [[[[w - MARGIN[0], s - MARGIN[1]], [e + MARGIN[0], s - MARGIN[1]], [e + MARGIN[0], n + MARGIN[1]],
               [w - MARGIN[0], n + MARGIN[1]], [w - MARGIN[0], s - MARGIN[1]]]]
             for r in meta["regions"] for (s, w), (n, e) in [r["bounds"]]]
    bbox, manifest = json.dumps(rects), out / "usa.json"
    info = json.loads(manifest.read_text()) if manifest.exists() else {}
    stale = bool(info) and info.get("bbox") != bbox
    with httpx.Client(follow_redirects=True, timeout=120) as client:
        if force or stale or not tiles.exists():
            build = latest_build(client)
            pmtiles = shutil.which("pmtiles")
            if not pmtiles:
                raise SystemExit("pmtiles CLI not found; run inside `mise exec --`")
            tmp, region_file = tiles.with_suffix(".tmp.pmtiles"), full / "region.geojson"
            region_file.write_text(json.dumps({"type": "Feature", "properties": {}, "geometry": {"type": "MultiPolygon", "coordinates": rects}}))
            subprocess.run([pmtiles, "extract", PLANET.format(date=build), str(tmp), f"--region={region_file}", f"--maxzoom={MAX_ZOOM}"], check=True)
            tmp.replace(tiles)
            info = {"planet_build": build, "bbox": bbox, "maxzoom": MAX_ZOOM}
        if force or not all(p.startswith("tiles/") and (out / p).exists() for p in info.get("parts") or [""]):
            previous = [p for p in info.get("parts", []) if p.startswith("tiles/")]
            info = split(tiles, out, {k: info.get(k) for k in ("planet_build", "bbox", "maxzoom")}, previous)
            manifest.write_text(json.dumps(info))
        assets = out / "assets"
        if force or not assets.exists():
            shutil.rmtree(assets, ignore_errors=True)
            with tarfile.open(fileobj=io.BytesIO(client.get(ASSETS).raise_for_status().content), mode="r:gz") as tar:
                for m in tar.getmembers():
                    if not m.isfile() or "/" not in m.name:
                        continue
                    rel = m.name.split("/", 1)[1]
                    if (rel.startswith("fonts/") and rel.split("/")[1] in FONTS) or (
                            rel.startswith("sprites/v4/") and rel.split("/")[-1].split(".")[0].split("@")[0] in SPRITES):
                        dest = assets / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(tar.extractfile(m).read())

    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"basemap: {tiles.name} {tiles.stat().st_size / 1e6:,.0f} MB in {len(info['parts'])} pieces, "
          f"assets and tiles {size / 1e6:,.0f} MB -> {out}")
