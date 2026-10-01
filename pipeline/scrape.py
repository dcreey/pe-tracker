"""Free website scrape for dentists and vets (pilot).

For a sample of places that have a website: fetch the homepage plus up to three legal/about
pages (about, team, privacy, terms), politely (robots.txt honored, identifying User-Agent, one
request per host at a time, small timeouts), and pull out *ownership signals*: copyright
holders, "part of / affiliated with / managed by / powered by" sentences, and the domains of
outbound footer links. Nothing is classified here; classify.py matches the signals against
config/pe_firms.yaml. Results are cached per site in raw/web/, so reruns only fetch new sites.

No paid API and no LLM: signals are regex-extracted and matched against a curated list.
"""

import hashlib
import json
import random
import re
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx
import polars as pl

from . import paths
from .region import Region

UA = "pe-tracker-research/0.1 (+https://github.com/dcreey/pe-tracker; ownership research, respects robots.txt)"
MAX_BYTES = 1_500_000
EXTRA_PAGES = 3
PAGE_HINT = re.compile(r"about|team|privacy|terms|legal|notice|hipaa|who-we-are|our-story", re.I)
SIGNAL_RX = re.compile(
    r"[^.\n]{0,120}\b(?:part of|a (?:division|brand|practice|partner) of|affiliated with|"
    r"managed by|powered by|supported by|in partnership with|dental support organization|"
    r"joined (?:the )?[A-Z][\w&' -]{2,40}(?: family| network| partners| group)?|"
    r"a [A-Z][\w&' -]{2,40} (?:partner|affiliated) (?:practice|clinic|hospital))\b[^.\n]{0,120}",
)
COPYRIGHT_RX = re.compile(r"(?:©|&copy;|copyright)\s*(?:\(c\)\s*)?(?:\d{4}(?:\s*[-–]\s*\d{4})?)?\s*[,.]?\s*([^|.\n]{3,80})", re.I)


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._skip = 0
        self._href = None
        self._label: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._label = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip = max(0, self._skip - 1)
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join(self._label).strip()))
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        d = " ".join(data.split())
        if d:
            self.text.append(d)
            if self._href is not None:
                self._label.append(d)


def _parse(html: str) -> _Page:
    p = _Page()
    try:
        p.feed(html)
    except Exception:  # malformed HTML: use what was parsed so far
        pass
    return p


def _allowed(client: httpx.Client, url: str) -> bool:
    u = urlparse(url)
    rp = urllib.robotparser.RobotFileParser()
    try:
        r = client.get(f"{u.scheme}://{u.netloc}/robots.txt", timeout=8)
        if r.status_code >= 400:
            return True  # no robots.txt: allowed
        rp.parse(r.text.splitlines())
        return rp.can_fetch(UA, url)
    except httpx.HTTPError:
        return True


def _get(client: httpx.Client, url: str) -> tuple[str, str] | None:
    try:
        with client.stream("GET", url, timeout=15) as r:
            if r.status_code >= 400 or "html" not in r.headers.get("content-type", "html"):
                return None
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    break
            return str(r.url), body.decode(r.encoding or "utf-8", errors="replace")
    except httpx.HTTPError:
        return None


def scrape_site(site_id: str, website: str) -> dict:
    url = website if website.startswith("http") else f"https://{website}"
    out = {"id": site_id, "website": website, "status": "failed", "pages": [], "signals": [], "link_domains": []}
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True) as client:
        if not _allowed(client, url):
            out["status"] = "robots_blocked"
            return out
        home = _get(client, url)
        if not home:
            return out
        final_url, html = home
        host = urlparse(final_url).netloc.removeprefix("www.")
        page = _parse(html)
        pages = [(final_url, page)]
        seen = {final_url}
        for href, label in page.links:
            if len(pages) > EXTRA_PAGES:
                break
            full = urljoin(final_url, href).split("#")[0]
            u = urlparse(full)
            if u.netloc.removeprefix("www.") != host or full in seen or not (PAGE_HINT.search(u.path) or PAGE_HINT.search(label)):
                continue
            seen.add(full)
            got = _get(client, full)
            if got:
                pages.append((got[0], _parse(got[1])))
        signals, domains = [], set()
        for page_url, p in pages:
            text = " ".join(p.text)
            signals += [m.group(0).strip() for m in SIGNAL_RX.finditer(text)]
            signals += [f"© {m.group(1).strip()}" for m in COPYRIGHT_RX.finditer(text)]
            for href, _ in p.links:
                d = urlparse(urljoin(page_url, href)).netloc.removeprefix("www.")
                if d and d != host:
                    domains.add(d)
        out.update(
            status="ok", pages=[u for u, _ in pages], link_domains=sorted(domains)[:80],
            signals=list(dict.fromkeys(s[:240] for s in signals))[:25],
            title=" ".join(pages[0][1].text[:12])[:120],
        )
    return out


def _cache(site_id: str):
    return paths.ensure(paths.RAW / "web") / f"{hashlib.sha1(site_id.encode()).hexdigest()[:16]}.json"


def run(region: Region, limit: int = 100, seed: int = 7, workers: int = 8, industries=("dentist", "veterinarian")) -> None:
    df = pl.read_parquet(region.staged / "facilities.parquet")
    pool = df.filter(pl.col("industry").is_in(list(industries)) & (pl.col("website") != "")).sort("id")
    rows = pool.select("id", "website", "industry").rows()
    random.Random(seed).shuffle(rows)  # same sample every run, so --limit only ever grows it
    # The pilot sample is split evenly across industries so neither one starves.
    by_ind = {i: [r for r in rows if r[2] == i] for i in industries}
    sample = [r for group in zip(*by_ind.values()) for r in group][:limit] if limit else rows
    todo = [(i, w) for i, w, _ in sample if not _cache(i).exists()]
    print(f"  {len(sample)} sampled, {len(todo)} to fetch ({len(pool)} places have websites)", flush=True)

    def work(item):
        i, w = item
        res = scrape_site(i, w)
        _cache(i).write_text(json.dumps(res))
        return res["status"]

    with ThreadPoolExecutor(workers) as ex:
        statuses = list(ex.map(work, todo))
    for s in sorted(set(statuses)):
        print(f"    {s}: {statuses.count(s)}")

    results = [json.loads(_cache(i).read_text()) for i, _, _ in sample if _cache(i).exists()]
    pl.DataFrame(
        [{"id": r["id"], "scrape_status": r["status"], "signals": r["signals"], "link_domains": r["link_domains"], "pages": len(r["pages"])} for r in results],
        schema={"id": pl.String, "scrape_status": pl.String, "signals": pl.List(pl.String), "link_domains": pl.List(pl.String), "pages": pl.Int64},
    ).write_parquet(region.staged / "web_signals.parquet")
