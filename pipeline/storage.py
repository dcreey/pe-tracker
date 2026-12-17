"""Sync pipeline data with the GCS buckets defined in infra/terraform.

  push   local data/ -> buckets (staged Parquet, site JSON) and web/ -> the site bucket root
  pull   buckets -> local data/ (fresh machine: restore staged data)

Uses `gcloud storage rsync`: incremental and parallel. Bucket names come from config/gcp.yaml.
"""

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import paths

MIRROR = ["--delete-unmatched-destination-objects"]
# Caching (docs/infrastructure.md, "Caching"). Files with a content hash in their name never change: cached
# forever everywhere. Everything else is cached for a year by a CDN (s-maxage), which the CDN purge after each
# push clears, and for 5 minutes by browsers, which can't be purged. web/_config/nginx.conf sets the same
# headers for the Cloud Run service, which ignores this object metadata.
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


def push() -> None:
    size_gate()
    for t in trees():
        if t.local.exists() and any(t.local.iterdir()):
            _rsync(str(t.local), t.remote, t.push_flags)


def pull() -> None:
    for t in trees():
        if t.pull:
            paths.ensure(t.local)
            _rsync(t.remote, str(t.local), [])
