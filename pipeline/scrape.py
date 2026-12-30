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
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx
import polars as pl

from . import paths
from .region import Region

UA = "pe-tracker-research/0.1 (+https://github.com/dcreey/pe-tracker; ownership research, respects robots.txt)"
MAX_BYTES = 1_500_000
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


KINDS = ("privacy", "terms", "about")
# Which link text/paths mean which page. Checked in this order, so a "privacy & terms" link
# counts as privacy first and the terms probe still runs if no separate terms page turns up.
KIND_RX = {
    "privacy": re.compile(r"privacy|hipaa|npp\b|notice-of-privacy", re.I),
    "terms": re.compile(r"terms|conditions|legal|disclaimer|\btos\b", re.I),
    "about": re.compile(r"about|team|our-story|story|who-we-are|our-practice|doctors?|providers?|staff|meet", re.I),
}
# A page only counts toward coverage if its text actually talks about the topic (soft-404 guard).
KIND_WORDS = {"privacy": re.compile(r"privacy", re.I), "terms": re.compile(r"terms|conditions|disclaimer", re.I),
              "about": re.compile(r"about|our (?:team|story|practice|doctors)|meet", re.I)}
PROBES = {
    "privacy": ["/privacy-policy", "/privacy", "/privacy-policy/", "/privacy-notice", "/notice-of-privacy-practices", "/hipaa"],
    "terms": ["/terms-of-service", "/terms", "/terms-and-conditions", "/terms-of-use", "/legal", "/disclaimer"],
    "about": ["/about-us", "/about", "/our-team", "/meet-the-team", "/our-story"],
}
# Phrases that suggest a rename, sale or closure; kept as short snippets for a person to review.
CHANGE_RX = re.compile(
    r"[^.\n]{0,80}\b(?:formerly(?: known as)?|now part of|has joined|have joined|recently (?:joined|acquired|sold)|under new "
    r"(?:ownership|management)|new name|rebrand\w*|acquired by|merged with|permanently closed|no longer (?:in business|open|"
    r"accepting)|has closed|we have moved)\b[^.\n]{0,80}", re.I)
OUT_OF_STATE_RX = re.compile(r"\b([A-Z]{2})\s+\d{5}(?:-\d{4})?\b")
STATES = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
TEXT_CAP = 3000  # chars kept from the start and from the end of each page (owners are named in intros and footers)
PER_KIND = 2  # pages fetched per kind (a site often splits "Terms" and "Terms of use")
WAYBACK = "https://web.archive.org/web/2id_/{}"  # nearest snapshot to "2xxx", raw (no toolbar)


def _allowed(client: httpx.Client, url: str, cache: dict) -> bool:
    u = urlparse(url)
    host = u.netloc
    if host not in cache:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = client.get(f"{u.scheme}://{host}/robots.txt", timeout=8)
            if r.status_code < 400:
                rp.parse(r.text.splitlines())
                cache[host] = rp
            else:
                cache[host] = None  # no robots.txt: allowed
        except httpx.HTTPError:
            cache[host] = None
    rp = cache[host]
    return rp is None or rp.can_fetch(UA, url)


def _get(client: httpx.Client, url: str, timeout: int = 15) -> tuple[str, str] | None:
    try:
        with client.stream("GET", url, timeout=timeout) as r:
            if r.status_code >= 400 or "html" not in r.headers.get("content-type", "html"):
                return None
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    break
            return str(r.url), body.decode(r.encoding or "utf-8", errors="replace")
    except (httpx.HTTPError, ValueError):
        return None


def _kind_of(href: str, label: str, host: str, link_host: str) -> str | None:
    path = urlparse(href).path
    text = f"{path} {label}"
    for kind in KINDS:
        if KIND_RX[kind].search(text):
            # Legal pages are often hosted by the owner or a vendor, so they may be off-host;
            # "about" pages only count on the practice's own site.
            return kind if (kind != "about" or link_host == host) else None
    return None


def scrape_site(site_id: str, website: str, renderer=None) -> dict:
    """`renderer(url) -> (final_url, html) | None` swaps plain HTTP for a headless browser (JS sites)."""
    url = website if website.startswith("http") else f"https://{website}"
    out = {"v": 4, "id": site_id, "website": website, "status": "failed", "pages": [], "signals": [],
           "link_domains": [], "coverage": dict.fromkeys(KINDS, False), "thin": False, "wayback": None,
           "rendered": renderer is not None, "texts": [], "leads": [], "change_signals": [], "final_host": "",
           "read_on": date.today().isoformat()}
    robots: dict = {}
    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True) as client:
        if not _allowed(client, url, robots):
            out["status"] = "robots_blocked"
            return out
        get = renderer or (lambda u: _get(client, u))
        home = get(url)
        via_archive = False
        if not home:
            # Dead or blocking site: use the Internet Archive's nearest snapshot instead.
            home = _get(client, WAYBACK.format(url), timeout=15)
            via_archive = home is not None
            if not home:
                return out
        def fetch(u: str):
            if via_archive:
                got = _get(client, WAYBACK.format(u), timeout=15)
                return (u, got[1]) if got else None
            return get(u)

        final_url, html = home
        if via_archive:
            m = re.search(r"/web/(\d{14})id_/", final_url)
            out["wayback"] = m.group(1) if m else "unknown"
            final_url = url
        host = urlparse(final_url).netloc.removeprefix("www.")
        home_page = _parse(html)
        pages = [(final_url, "home", home_page)]
        seen = {final_url}
        cands: dict[str, list[str]] = {k: [] for k in KINDS}
        for href, label in home_page.links:
            full = urljoin(final_url, href).split("#")[0]
            u = urlparse(full)
            if u.scheme not in ("http", "https") or full in seen:
                continue
            kind = _kind_of(full, label, host, u.netloc.removeprefix("www."))
            if kind and full not in cands[kind]:
                cands[kind].append(full)

        def take(kind: str, full: str) -> bool:
            if full in seen:
                return False
            seen.add(full)
            if not via_archive and not _allowed(client, full, robots):
                return False
            got = fetch(full)
            if not got:
                return False
            page = _parse(got[1])
            if not KIND_WORDS[kind].search(" ".join(page.text)[:20000]):
                return False
            pages.append((full, kind, page))
            out["coverage"][kind] = True
            return True

        for kind in KINDS:  # legal pages first: they are where owners are named
            got = 0
            for full in cands[kind]:
                if got >= PER_KIND:
                    break
                got += take(kind, full)
            if not got:  # nothing linked (or linked pages were empty): probe the usual paths
                base = f"{urlparse(final_url).scheme}://{urlparse(final_url).netloc}"
                for path in PROBES[kind]:
                    if take(kind, base + path):
                        break

        signals, domains, texts, leads, changes = [], set(), [], [], []
        for page_url, kind, p in pages:
            text = " ".join(p.text)
            clipped = text if len(text) <= 2 * TEXT_CAP else text[:TEXT_CAP] + " … " + text[-TEXT_CAP:]
            texts.append({"kind": kind, "url": page_url, "text": clipped})
            if kind in ("privacy", "terms"):  # a legal contact outside the practice's own state is a lead
                for m in OUT_OF_STATE_RX.finditer(text):
                    if m.group(1) in STATES:  # every state; classify drops the practice's own
                        leads.append(f"{m.group(1)}|{text[max(0, m.start() - 130): m.end()].strip()}")
            if kind in ("home", "about"):
                changes += [m.group(0).strip() for m in CHANGE_RX.finditer(text)]
            signals += [m.group(0).strip() for m in SIGNAL_RX.finditer(text)]
            signals += [f"© {m.group(1).strip()}" for m in COPYRIGHT_RX.finditer(text)]
            for href, _ in p.links:
                d = urlparse(urljoin(page_url, href)).netloc.removeprefix("www.")
                if d and d != host and "archive.org" not in d:
                    domains.add(d)
        out.update(
            status="wayback" if via_archive else "ok",
            pages=[{"url": u, "kind": k} for u, k, _ in pages], link_domains=sorted(domains)[:80],
            signals=list(dict.fromkeys(s[:240] for s in signals))[:40],
            thin=len(" ".join(home_page.text)) < 300,  # likely a JavaScript-rendered shell
            texts=texts, leads=list(dict.fromkeys(leads))[:6], change_signals=list(dict.fromkeys(c[:200] for c in changes))[:5],
            final_host=host,
        )
    return out


def _cache(site_id: str):
    return paths.ensure(paths.RAW / "web") / f"{hashlib.sha1(site_id.encode()).hexdigest()[:16]}.json"


class _Browser:
    """One headless Chromium per worker thread (Playwright's sync API is not thread-safe)."""

    def __init__(self):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch()
        self._page = self._browser.new_context(user_agent=UA).new_page()

    def __call__(self, url: str):
        try:
            resp = self._page.goto(url, wait_until="networkidle", timeout=25000)
            if resp is not None and resp.status >= 400:
                return None
        except Exception as e:
            # networkidle never settles on chatty sites: use what rendered. A dead domain or a
            # refused connection leaves the blank page, which is a failure, not content.
            if "Timeout" not in type(e).__name__ or self._page.url in ("", "about:blank"):
                return None
        try:
            return self._page.url, self._page.content()
        except Exception:
            return None

    def close(self):
        try:  # must run on the owning thread; at process exit Chromium dies with us anyway
            self._browser.close()
            self._pw.stop()
        except Exception:
            pass


def _resolves(website: str) -> bool:
    """Dead domains (no DNS record) can't be fixed by a browser; skip them."""
    import socket

    socket.setdefaulttimeout(6)
    host = urlparse(website if website.startswith("http") else f"https://{website}").hostname
    try:
        socket.getaddrinfo(host, 443)
        return True
    except (socket.gaierror, UnicodeError, TypeError):
        return False


def render_thin(workers: int = 6, ids: set[str] | None = None) -> int:
    """Re-scrape JavaScript-rendered sites (thin homepage) and failed sites with a headless browser."""
    import threading

    recs = [json.loads(f.read_text()) for f in (paths.RAW / "web").glob("*.json")]
    recs = [r for r in recs if r.get("v") == 4 and not r.get("rendered")]
    failed = [r for r in recs if r["status"] == "failed"]
    with ThreadPoolExecutor(64) as ex:  # DNS lookups of dead domains are slow one at a time
        alive = {r["id"] for r, ok in zip(failed, ex.map(lambda r: _resolves(r["website"]), failed)) if ok}
    todo = [(r["id"], r["website"]) for r in recs
            if r["id"] in alive or (r.get("thin") and r["status"] in ("ok", "wayback"))]
    if ids is not None:  # targeted recheck (e.g. blank pages that might be JavaScript-only sites)
        every = [json.loads(f.read_text()) for f in (paths.RAW / "web").glob("*.json")]
        todo = [(r["id"], r["website"]) for r in every if r["id"] in ids and r.get("v") == 4 and not r.get("rendered")]
    print(f"  {len(todo)} JavaScript-rendered sites to (re)try in a headless browser", flush=True)
    local = threading.local()
    browsers = []

    def work(item):
        if not hasattr(local, "b"):
            local.b = _Browser()
            browsers.append(local.b)
        i, w = item
        res = scrape_site(i, w, renderer=local.b)
        old = json.loads(_cache(i).read_text())
        # Keep the rendered result only if it found something the plain fetch did not.
        better = sum(res["coverage"].values()) > sum(old["coverage"].values()) or len(res["pages"]) > len(old["pages"])
        if res["status"] in ("ok", "wayback") and (better or old["status"] == "failed"):
            _cache(i).write_text(json.dumps(res))
            return 1
        old["rendered"] = True
        _cache(i).write_text(json.dumps(old))
        return 0

    with ThreadPoolExecutor(workers) as ex:
        improved = sum(ex.map(work, todo))
    for b in browsers:
        b.close()
    return improved


def _fresh(site_id: str) -> bool:
    c = _cache(site_id)
    return c.exists() and json.loads(c.read_text()).get("v") == 4


def run(region: Region, limit: int = 100, seed: int = 7, workers: int = 24, industries=("dentist", "veterinarian"), render: bool = False) -> None:
    df = pl.read_parquet(region.staged / "facilities.parquet")
    pool = df.filter(pl.col("industry").is_in(list(industries)) & (pl.col("website") != "")).sort("id")
    rows = pool.select("id", "website", "industry").rows()
    random.Random(seed).shuffle(rows)  # same sample every run, so --limit only ever grows it
    # The pilot sample is split evenly across industries so neither one starves.
    by_ind = {i: [r for r in rows if r[2] == i] for i in industries}
    sample = [r for group in zip(*by_ind.values()) for r in group][:limit] if limit else rows
    todo = [(i, w) for i, w, _ in sample if not _fresh(i)]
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

    if render:
        print(f"  rendered pass improved {render_thin()} sites", flush=True)
    results = [json.loads(_cache(i).read_text()) for i, _, _ in sample if _fresh(i)]
    pl.DataFrame(
        [{"id": r["id"], "scrape_status": r["status"], "signals": r["signals"], "link_domains": r["link_domains"],
          "pages": len(r["pages"]), "has_privacy": r["coverage"]["privacy"], "has_terms": r["coverage"]["terms"],
          "has_about": r["coverage"]["about"], "thin": r["thin"], "wayback": r["wayback"], "rendered": r.get("rendered", False),
          "leads": r["leads"], "change_signals": r["change_signals"], "final_host": r["final_host"],
          "home_url": r["pages"][0]["url"] if r["pages"] else "", "read_on": r.get("read_on")} for r in results],
        schema={"id": pl.String, "scrape_status": pl.String, "signals": pl.List(pl.String), "link_domains": pl.List(pl.String),
                "pages": pl.Int64, "has_privacy": pl.Boolean, "has_terms": pl.Boolean, "has_about": pl.Boolean,
                "thin": pl.Boolean, "wayback": pl.String, "rendered": pl.Boolean, "leads": pl.List(pl.String),
                "change_signals": pl.List(pl.String), "final_host": pl.String, "home_url": pl.String, "read_on": pl.String},
    ).write_parquet(region.staged / "web_signals.parquet")
    # Legal/about page text, so owners can be matched against any list later without re-fetching.
    pl.DataFrame(
        [{"id": r["id"], "text": "\n".join(f"[{t['kind']}] {t['text']}" for t in r["texts"])} for r in results if r["texts"]],
        schema={"id": pl.String, "text": pl.String},
    ).write_parquet(region.staged / "web_texts.parquet", compression="zstd")
    ok = [r for r in results if r["status"] in ("ok", "wayback")]
    if ok:
        n = len(ok)
        print(f"  coverage of {n} loaded sites: " + ", ".join(f"{k} {sum(r['coverage'][k] for r in ok) * 100 // n}%" for k in KINDS)
              + f"; {sum(r['status'] == 'wayback' for r in ok)} via Internet Archive; {sum(r['thin'] for r in ok)} look JS-rendered")
