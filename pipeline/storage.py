"""Sync pipeline data with the GCS buckets defined in infra/terraform.

  push   local data/ -> buckets (staged Parquet, site JSON) and web/ -> the site bucket root
  pull   buckets -> local data/ (fresh machine: restore staged data)

Uses `gcloud storage rsync`: incremental and parallel. Bucket names come from config/gcp.yaml.
"""

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import paths

MIRROR = ["--delete-unmatched-destination-objects"]
# Caching (docs/cdn.md, "Caching"). The Cloud Run service ignores this object metadata: web/_config/nginx.conf
# sets the headers visitors get. There, files with a content hash in their name, and any request with ?v=, are
# cached forever; map fonts and icons for a year at the CDN; everything else is re-checked every 60 seconds, so a
# push needs no CDN purge (stamped_web() puts the ?v= on app.js and styles.css).
FOREVER = ["--cache-control", "public, max-age=31536000, immutable"]
LONG = ["--cache-control", "public, max-age=300, s-maxage=31536000"]
# Largest file the site may publish: CDNs only cache files up to a size (512 MB on Cloudflare's free plan),
# and a cache miss on a big file is slow and costly. Bigger outputs must be split (see basemap.py).
MAX_FILE = 128 * 1024 * 1024


@dataclass
class Tree:
    local: Path
    remote: str
    push_flags: list[str]
    pull: bool = True


def trees() -> list[Tree]:
    b = yaml.safe_load((paths.CONFIG / "gcp.yaml").read_text())["buckets"]
    return [
        Tree(paths.STAGED, f"gs://{b['staged']}", MIRROR),
        Tree(paths.RAW, f"gs://{b['raw']}", ["--exclude", "(nppes|ilsos)/.*"], pull=False),  # the 1.2 GB NPPES archive is re-downloadable
        Tree(paths.OUT / "data", f"gs://{b['site']}/data", [*MIRROR, *LONG]),
        # Base map: content-named pieces first, then the list naming them (basemap.py keeps the previous build's
        # pieces for pages still open on it). The whole archive, _basemap_full/, is never published.
        Tree(paths.OUT / "_basemap" / "tiles", f"gs://{b['site']}/basemap/tiles", [*MIRROR, *FOREVER], pull=False),
        Tree(paths.OUT / "_basemap" / "assets", f"gs://{b['site']}/basemap/assets", [*MIRROR, *LONG], pull=False),
        Tree(paths.OUT / "_basemap", f"gs://{b['site']}/basemap", [*LONG, "--exclude", "(tiles|assets)/.*"], pull=False),
        # The web app lives at the site bucket root next to data/; not mirrored, or it would delete data/.
        Tree(paths.ROOT / "web", f"gs://{b['site']}", LONG, pull=False),
    ]


def _rsync(src: str, dst: str, flags: list[str]) -> None:
    gcloud = shutil.which("gcloud")
    if not gcloud:
        raise SystemExit("gcloud not found; run inside `mise exec --` (see docs/infrastructure.md)")
    cmd = [gcloud, "storage", "rsync", "--recursive", "--gzip-in-flight-all", *flags, src, dst]
    print("  gcloud " + " ".join(cmd[1:]), flush=True)
    subprocess.run(cmd, check=True)


def size_gate() -> None:
    """Refuse to publish a site file over MAX_FILE."""
    site = yaml.safe_load((paths.CONFIG / "gcp.yaml").read_text())["buckets"]["site"]
    big = []
    for t in trees():
        if not t.remote.startswith(f"gs://{site}") or not t.local.exists():
            continue
        big += [f"{p} ({p.stat().st_size / 2**20:,.0f} MiB)" for p in t.local.rglob("*")
                if p.is_file() and p.stat().st_size > MAX_FILE and str(p) not in " ".join(big)]
    if big:
        raise SystemExit(f"push refused: site files over {MAX_FILE // 2**20} MiB (split them; see basemap.py):\n  " + "\n  ".join(big))


def dates_gate() -> None:
    """Refuse to publish data without the dates every entry shows (lab rule 38)."""
    meta = paths.OUT / "data" / "meta.json"
    if meta.exists() and "dates" not in json.loads(meta.read_text()):
        raise SystemExit("push refused: data/out/data/meta.json has no dates (run `pipeline dates` first)")


def push() -> None:
    size_gate()
    dates_gate()
    for t in trees():
        if not (t.local.exists() and any(t.local.iterdir())):
            continue
        if t.local == paths.ROOT / "web":
            # The page goes last, so it never names a stamped script that isn't uploaded yet.
            web = stamped_web()
            try:
                _rsync(str(web), t.remote, [*t.push_flags, "--exclude", r"index\.html$"])
                cmd = [shutil.which("gcloud") or "gcloud", "storage", "cp", *t.push_flags, str(web / "index.html"), f"{t.remote}/"]
                print("  gcloud " + " ".join(cmd[1:]), flush=True)
                subprocess.run(cmd, check=True)
            finally:
                shutil.rmtree(web)
        else:
            _rsync(str(t.local), t.remote, t.push_flags)


SITE = "https://who-owns-it.usefulailab.org"


def sitemap_xml(built: str) -> str:
    """sitemap.xml for the site. Every view (filters, search, a selected business or owner) is state in the one
    page's URL, not a page of its own, so the home page is the only URL; its lastmod is the data's build date."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", built):
        raise SystemExit(f"push refused: meta.json 'built' is not a date: {built!r}")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"  <url><loc>{SITE}/</loc><lastmod>{built}</lastmod></url>\n"
            "</urlset>\n")


def stamped_web() -> Path:
    """A temporary copy of web/ whose index.html loads `app.js?v=<content hash>` and `styles.css?v=<content hash>`.
    nginx caches any ?v= request for a year and the page itself for 60 seconds (web/_config/nginx.conf), so a push
    reaches visitors within a minute without purging the CDN, and a page never runs another version's script.
    It also writes sitemap.xml with the data's build date (meta.json) as lastmod. The caller removes the copy."""
    meta = paths.OUT / "data" / "meta.json"
    if not meta.exists():
        raise SystemExit("push refused: data/out/data/meta.json is missing (run `pipeline build` first)")
    built = json.loads(meta.read_text())["built"]
    out = Path(tempfile.mkdtemp(prefix="web-"))
    shutil.copytree(paths.ROOT / "web", out, dirs_exist_ok=True)
    (out / "sitemap.xml").write_text(sitemap_xml(built))
    page = out / "index.html"
    html = page.read_text()
    for name in ("app.js", "styles.css"):
        digest = hashlib.sha256((out / name).read_bytes()).hexdigest()[:12]
        if html.count(f'"{name}"') != 1:
            raise SystemExit(f"push refused: web/index.html must load \"{name}\" exactly once (it is stamped with ?v=)")
        html = html.replace(f'"{name}"', f'"{name}?v={digest}"')
    page.write_text(html)
    return out


def pull() -> None:
    for t in trees():
        if t.pull:
            paths.ensure(t.local)
            _rsync(t.remote, str(t.local), [])
