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
from .candidates import STATES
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
KINDS = ("privacy", "terms", "about")
KIND_RX = {
    "privacy": re.compile(r"privacy|hipaa|npp\b|notice-of-privacy", re.I),
    "terms": re.compile(r"terms|conditions|legal|disclaimer|\btos\b", re.I),
    "about": re.compile(r"about|team|our-story|story|who-we-are|our-practice|doctors?|providers?|staff|meet", re.I),
}
KIND_WORDS = {"privacy": re.compile(r"privacy", re.I), "terms": re.compile(r"terms|conditions|disclaimer", re.I),
              "about": re.compile(r"about|our (?:team|story|practice|doctors)|meet", re.I)}
PROBES = {
    "privacy": ["/privacy-policy", "/privacy", "/privacy-policy/", "/privacy-notice", "/notice-of-privacy-practices", "/hipaa"],
    "terms": ["/terms-of-service", "/terms", "/terms-and-conditions", "/terms-of-use", "/legal", "/disclaimer"],
    "about": ["/about-us", "/about", "/our-team", "/meet-the-team", "/our-story"],
}
CHANGE_RX = re.compile(
    r"[^.\n]{0,80}\b(?:formerly(?: known as)?|now part of|has joined|have joined|recently (?:joined|acquired|sold)|under new "
    r"(?:ownership|management)|new name|rebrand\w*|acquired by|merged with|permanently closed|no longer (?:in business|open|"
    r"accepting)|has closed|we have moved)\b[^.\n]{0,80}", re.I)
OUT_OF_STATE_RX = re.compile(r"\b([A-Z]{2})\s+\d{5}(?:-\d{4})?\b")
TEXT_CAP, PER_KIND = 3000, 2
WAYBACK = "https://web.archive.org/web/2id_/{}"


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text, self.links, self._skip, self._href, self._label = [], [], 0, None, []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag == "a":
            self._href, self._label = dict(attrs).get("href"), []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href:
            self.links.append((self._href, " ".join(self._label).strip()))
            self._href = None

    def handle_data(self, data):
        if not self._skip and (d := " ".join(data.split())):
            self.text.append(d)
            if self._href is not None:
                self._label.append(d)


def _parse(html: str) -> _Page:
    p = _Page()
    try:
        p.feed(html)
    except Exception:
        pass
    return p


def _allowed(client: httpx.Client, url: str, cache: dict) -> bool:
    u = urlparse(url)
    if u.netloc not in cache:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = client.get(f"{u.scheme}://{u.netloc}/robots.txt", timeout=8)
            cache[u.netloc] = (rp.parse(r.text.splitlines()), rp)[1] if r.status_code < 400 else None
        except httpx.HTTPError:
            cache[u.netloc] = None
    return cache[u.netloc] is None or cache[u.netloc].can_fetch(UA, url)


def _get(client: httpx.Client, url: str, timeout: int = 15) -> tuple[str, str] | None:
    try:
        with client.stream("GET", url, timeout=timeout) as r:
            if r.status_code >= 400 or "html" not in r.headers.get("content-type", "html").lower():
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
    text = f"{urlparse(href).path} {label}"
    for kind in KINDS:
        if KIND_RX[kind].search(text):
            return kind if (kind != "about" or link_host == host) else None
    return None


def scrape_site(site_id: str, website: str, renderer=None) -> dict:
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
        home, via_archive = get(url), False
        if not home:
            home = _get(client, WAYBACK.format(url), timeout=15)
            if not home:
                return out
            via_archive = True
        fetch = (lambda u: (u, g[1]) if (g := _get(client, WAYBACK.format(u), timeout=15)) else None) if via_archive else get
        final_url, html = home
        if via_archive:
            m = re.search(r"/web/(\d{14})id_/", final_url)
            out["wayback"], final_url = (m.group(1) if m else "unknown"), url
        host, home_page = urlparse(final_url).netloc.removeprefix("www."), _parse(html)
        pages, seen, cands = [(final_url, "home", home_page)], {final_url}, {k: [] for k in KINDS}
        for href, label in home_page.links:
            full = urljoin(final_url, href).split("#")[0]
            u = urlparse(full)
            if u.scheme in ("http", "https") and full not in seen:
                kind = _kind_of(full, label, host, u.netloc.removeprefix("www."))
                if kind and full not in cands[kind]:
                    cands[kind].append(full)

        def take(kind: str, full: str) -> bool:
            if full in seen:
                return False
            seen.add(full)
            if not via_archive and not _allowed(client, full, robots):
                return False
            if not (got := fetch(full)):
                return False
            page = _parse(got[1])
            if not KIND_WORDS[kind].search(" ".join(page.text)[:20000]):
                return False
            pages.append((full, kind, page))
            out["coverage"][kind] = True
            return True

        base = f"{urlparse(final_url).scheme}://{urlparse(final_url).netloc}"
        for kind in KINDS:
            got = 0
            for full in cands[kind]:
                if got >= PER_KIND:
                    break
                got += take(kind, full)
            if not got:
                any(take(kind, base + path) for path in PROBES[kind])

        signals, domains, texts, leads, changes = [], set(), [], [], []
        for page_url, kind, p in pages:
            text = " ".join(p.text)
            texts.append({"kind": kind, "url": page_url, "text": text if len(text) <= 2 * TEXT_CAP else f"{text[:TEXT_CAP]} … {text[-TEXT_CAP:]}"})
            if kind in ("privacy", "terms"):
                leads += [f"{m.group(1)}|{text[max(0, m.start() - 130): m.end()].strip()}" for m in OUT_OF_STATE_RX.finditer(text) if m.group(1) in STATES]
            if kind in ("home", "about"):
                changes += [m.group(0).strip() for m in CHANGE_RX.finditer(text)]
            signals += [m.group(0).strip() for m in SIGNAL_RX.finditer(text)] + [f"© {m.group(1).strip()}" for m in COPYRIGHT_RX.finditer(text)]
            domains.update(d for href, _ in p.links if (d := urlparse(urljoin(page_url, href)).netloc.removeprefix("www.")) and d != host and "archive.org" not in d)
        out.update(
            status="wayback" if via_archive else "ok", pages=[{"url": u, "kind": k} for u, k, _ in pages],
            link_domains=sorted(domains)[:80], signals=list(dict.fromkeys(s[:240] for s in signals))[:40],
            thin=len(" ".join(home_page.text)) < 300, texts=texts, leads=list(dict.fromkeys(leads))[:6],
            change_signals=list(dict.fromkeys(c[:200] for c in changes))[:5], final_host=host,
        )
    return out


def _cache(site_id: str):
    return paths.ensure(paths.RAW / "web") / f"{hashlib.sha1(site_id.encode()).hexdigest()[:16]}.json"


class _Browser:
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
            if "Timeout" not in type(e).__name__ or self._page.url in ("", "about:blank"):
                return None
        try:
            return self._page.url, self._page.content()
        except Exception:
            return None

    def close(self):
        try:
            self._browser.close()
            self._pw.stop()
        except Exception:
            pass


def _resolves(website: str) -> bool:
    import socket

    socket.setdefaulttimeout(6)
    try:
        socket.getaddrinfo(urlparse(website if website.startswith("http") else f"https://{website}").hostname, 443)
        return True
    except (socket.gaierror, UnicodeError, TypeError):
        return False


def render_thin(workers: int = 6, ids: set[str] | None = None) -> int:
    import threading

    recs = [r for f in (paths.RAW / "web").glob("*.json") if (r := json.loads(f.read_text())).get("v") == 4 and not r.get("rendered")]
    if ids is not None:
        todo = [(r["id"], r["website"]) for r in recs if r["id"] in ids]
    else:
        failed = [r for r in recs if r["status"] == "failed"]
        with ThreadPoolExecutor(64) as ex:
            alive = {r["id"] for r, ok in zip(failed, ex.map(lambda r: _resolves(r["website"]), failed)) if ok}
        todo = [(r["id"], r["website"]) for r in recs if r["id"] in alive or (r.get("thin") and r["status"] in ("ok", "wayback"))]
    print(f"  {len(todo)} JavaScript-rendered sites to (re)try in a headless browser", flush=True)
    local, browsers = threading.local(), []

    def work(item):
        if not hasattr(local, "b"):
            local.b = _Browser()
            browsers.append(local.b)
        i, w = item
        res, old = scrape_site(i, w, renderer=local.b), json.loads(_cache(i).read_text())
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
    random.Random(seed).shuffle(rows)  # deterministic sample so --limit grows monotonically
    by_ind = {i: [r for r in rows if r[2] == i] for i in industries}
    sample = [r for group in zip(*by_ind.values()) for r in group][:limit] if limit else rows
    todo = [(i, w) for i, w, _ in sample if not _fresh(i)]
    print(f"  {len(sample)} sampled, {len(todo)} to fetch ({len(pool)} places have websites)", flush=True)

    def work(item):
        res = scrape_site(*item)
        _cache(item[0]).write_text(json.dumps(res))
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
    pl.DataFrame(
        [{"id": r["id"], "text": "\n".join(f"[{t['kind']}] {t['text']}" for t in r["texts"])} for r in results if r["texts"]],
        schema={"id": pl.String, "text": pl.String},
    ).write_parquet(region.staged / "web_texts.parquet", compression="zstd")
    if ok := [r for r in results if r["status"] in ("ok", "wayback")]:
        n = len(ok)
        print(f"  coverage of {n} loaded sites: " + ", ".join(f"{k} {sum(r['coverage'][k] for r in ok) * 100 // n}%" for k in KINDS)
              + f"; {sum(r['status'] == 'wayback' for r in ok)} via Internet Archive; {sum(r['thin'] for r in ok)} look JS-rendered")
