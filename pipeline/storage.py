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
        Tree(paths.OUT / "data", f"gs://{b['site']}/data", [*MIRROR, "--cache-control", "public, max-age=3600"]),
        Tree(paths.OUT / "_basemap", f"gs://{b['site']}/basemap", MIRROR, pull=False),
        # The web app lives at the site bucket root next to data/; not mirrored, or it would delete data/.
        Tree(paths.ROOT / "web", f"gs://{b['site']}", ["--cache-control", "no-cache"], pull=False),
    ]


def _rsync(src: str, dst: str, flags: list[str]) -> None:
    gcloud = shutil.which("gcloud")
    if not gcloud:
        raise SystemExit("gcloud not found; run inside `mise exec --` (see docs/infrastructure.md)")
    cmd = [gcloud, "storage", "rsync", "--recursive", "--gzip-in-flight-all", *flags, src, dst]
    print("  gcloud " + " ".join(cmd[1:]), flush=True)
    subprocess.run(cmd, check=True)


def push() -> None:
    for t in trees():
        if t.local.exists() and any(t.local.iterdir()):
            _rsync(str(t.local), t.remote, t.push_flags)


def pull() -> None:
    for t in trees():
        if t.pull:
            paths.ensure(t.local)
            _rsync(t.remote, str(t.local), [])
