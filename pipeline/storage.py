import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import paths

MIRROR = ["--delete-unmatched-destination-objects"]
FOREVER = ["--cache-control", "public, max-age=31536000, immutable"]
LONG = ["--cache-control", "public, max-age=300, s-maxage=31536000"]
MAX_FILE = 128 * 1024 * 1024  # CDN cache size cap; split larger outputs (see basemap.py)
SITE = "https://who-owns-it.usefulailab.org"


@dataclass
class Tree:
    local: Path
    remote: str
    push_flags: list[str]
    pull: bool = True


def trees() -> list[Tree]:
    b = paths.cfg("gcp.yaml")["buckets"]
    return [
        Tree(paths.STAGED, f"gs://{b['staged']}", MIRROR),
        Tree(paths.RAW, f"gs://{b['raw']}", ["--exclude", "(nppes|ilsos)/.*"], pull=False),
        Tree(paths.OUT / "data", f"gs://{b['site']}/data", [*MIRROR, *LONG]),
        Tree(paths.OUT / "_basemap" / "tiles", f"gs://{b['site']}/basemap/tiles", [*MIRROR, *FOREVER], pull=False),
        Tree(paths.OUT / "_basemap" / "assets", f"gs://{b['site']}/basemap/assets", [*MIRROR, *LONG], pull=False),
        Tree(paths.OUT / "_basemap", f"gs://{b['site']}/basemap", [*LONG, "--exclude", "(tiles|assets)/.*"], pull=False),
        Tree(paths.ROOT / "web", f"gs://{b['site']}", LONG, pull=False),  # not mirrored so data/ stays intact
    ]


def _rsync(src: str, dst: str, flags: list[str]) -> None:
    gcloud = shutil.which("gcloud")
    if not gcloud:
        raise SystemExit("gcloud not found; run inside `mise exec --` (see docs/infrastructure.md)")
    cmd = [gcloud, "storage", "rsync", "--recursive", "--gzip-in-flight-all", *flags, src, dst]
    print("  gcloud " + " ".join(cmd[1:]), flush=True)
    subprocess.run(cmd, check=True)


def size_gate() -> None:
    site = paths.cfg("gcp.yaml")["buckets"]["site"]
    seen, big = set(), []
    for t in trees():
        if not t.remote.startswith(f"gs://{site}") or not t.local.exists():
            continue
        for p in t.local.rglob("*"):
            if p.is_file() and p not in seen and p.stat().st_size > MAX_FILE:
                seen.add(p)
                big.append(f"{p} ({p.stat().st_size / 2**20:,.0f} MiB)")
    if big:
        raise SystemExit(f"push refused: site files over {MAX_FILE // 2**20} MiB (split them; see basemap.py):\n  " + "\n  ".join(big))


def dates_gate() -> None:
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
            # Upload index.html last so it never references unstaged ?v= assets.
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


def sitemap_xml(built: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", built):
        raise SystemExit(f"push refused: meta.json 'built' is not a date: {built!r}")
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"  <url><loc>{SITE}/</loc><lastmod>{built}</lastmod></url>\n</urlset>\n")


def stamped_web() -> Path:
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
