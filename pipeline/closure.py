"""Signals that a business may have closed. There is no free, reliable database of closed businesses,
so closure is inferred from evidence we already hold, never from one weak signal:

  strong   its own home/about page says it closed
  medium   its website is dead: the domain no longer exists, the site is a parked / for-sale page, or it
           is a blank page. A practice can change websites, so this is only a flag, and is dropped when an
           independent record (the NPI registry) shows the practice active.
Overture's own `permanently_closed` status is applied earlier (those places are removed outright).
"""

import math
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import polars as pl

from . import paths

# Statements about the business closing (not "closed on Sundays"); a retired partner is not a closure.
CLOSED_RX = re.compile(r"permanently closed|has permanently closed|we (?:have )?permanently closed|no longer in business|out of business|"
                       r"closed our doors|ceased operations|has ceased operating|we (?:have )?closed (?:our|the) (?:practice|clinic|office|doors)|"
                       r"this (?:practice|clinic|location|office) (?:is|has been) (?:now )?closed", re.I)
PARKED_TEXT_RX = re.compile(r"domain (?:is )?(?:for sale|may be for sale|has expired)|buy this domain|this domain (?:is parked|has expired)|"
                            r"hugedomains|sedoparking|account suspended|website (?:is )?(?:expired|suspended)|coming soon", re.I)
PARKED_PATH_RX = re.compile(r"^/(?:lander|parking|parked|domain[-_]?for[-_]?sale|forsale|sale)\b", re.I)
PARKED_HOST_RX = re.compile(r"hugedomains|sedo\.|dan\.com|afternic|bodis|parkingcrew|above\.com|domainsponsor", re.I)


def _host(website: str) -> str:
    return (urlparse(website if website.startswith("http") else f"https://{website}").hostname or "").lower().removeprefix("www.")


def dns_dead(hosts: set[str]) -> dict[str, bool]:
    """host -> True if the domain no longer resolves. Cached (a lookup of a dead domain is slow)."""
    cache_path = paths.ensure(paths.SHARED) / "dns_cache.parquet"
    known = dict(pl.read_parquet(cache_path).iter_rows()) if cache_path.exists() else {}
    todo = [h for h in hosts if h and h not in known]
    if todo:
        socket.setdefaulttimeout(5)

        def dead(h):
            try:
                socket.getaddrinfo(h, 443)
                return False
            except Exception:
                try:
                    socket.getaddrinfo(h, 80)
                    return False
                except Exception:
                    return True

        with ThreadPoolExecutor(64) as ex:
            known.update(zip(todo, ex.map(dead, todo)))
        pl.DataFrame({"host": list(known), "dead": list(known.values())}).write_parquet(cache_path)
    return known


_RELATED_RX = re.compile(r"dental|dentist|orthodont|periodon|endodont|oral surg|teeth|tooth|smile|veterinar|\bvet\b|animal|\bpets?\b|canine|feline|kennel|clinic|hospital|patients?", re.I)


def _defunct() -> list:
    import yaml
    cfg = yaml.safe_load((paths.CONFIG / "defunct_chains.yaml").read_text())["defunct"]
    return [(re.compile(d["match"], re.I), d["note"]) for d in cfg]


def _platforms() -> set[str]:
    import yaml
    return set(yaml.safe_load((paths.CONFIG / "web_platforms.yaml").read_text())["platforms"])


def _root(h: str) -> str:
    p = (h or "").lower().removeprefix("www.").split(".")
    return ".".join(p[-2:])


def site_note(row: dict, web: dict | None, text: str, dns: dict[str, bool], registry_active: bool) -> str:
    """Not a closure flag: something odd about the website that we show on the card without hiding the place."""
    if not web or not row.get("website") or _root(_host(row["website"])) in _platforms():
        return ""
    host = _host(row["website"])
    if web["scrape_status"] == "failed" and dns.get(host) and registry_active:
        return f"Its website ({host}) no longer exists, but the national provider registry still lists the practice. It may have a new site."
    final = (web.get("final_host") or "").lower().removeprefix("www.")
    if web["scrape_status"] == "ok" and final and _root(final) != _root(host):
        return f"Its website ({host}) now redirects to {final}. The practice may have been renamed, merged or sold."
    return ""


def note(row: dict, web: dict | None, text: str, dns: dict[str, bool], registry_active: bool) -> str:
    """'' if nothing suggests the business closed, else a short plain-language reason."""
    for rx, why in _defunct():
        if rx.search(row["name"] or "") or rx.search(row.get("website") or ""):
            return why
    if not web or not row.get("website"):
        return ""
    if _root(_host(row["website"])) in _platforms():  # a listing, booking or payment page, not the practice's own site
        return ""
    # A domain that now serves an unrelated site (sold, expired and reused) is gone as the practice's site.
    final = (web.get("final_host") or "").lower().removeprefix("www.")
    if web["scrape_status"] == "ok" and final and _root(final) != _root(_host(row["website"])):
        home = next((p for p in text.split("\n") if p.startswith("[home]")), "")
        if len(home) > 200 and not _RELATED_RX.search(home[:4000]):
            return f"Its website ({_host(row['website'])}) now redirects to {final}, an unrelated site."
    status = web["scrape_status"]
    if status in ("ok", "wayback") and text:
        home_about = "\n".join(p for p in text.split("\n") if p.startswith(("[home]", "[about]")))
        m = CLOSED_RX.search(home_about)
        if m:
            return f"Its own website says: “…{' '.join(home_about[max(0, m.start() - 60): m.end() + 60].split())}…”"
    if registry_active:  # an active NPI record outweighs a dead website
        return ""
    host = _host(row["website"])
    if status == "failed" and dns.get(host):
        return f"Its website ({host}) no longer exists."
    home_url = web.get("home_url") or ""
    if status == "ok" and home_url:
        u = urlparse(home_url)
        if PARKED_PATH_RX.search(u.path or "") or PARKED_HOST_RX.search(u.netloc or ""):
            return f"Its website ({host}) is a parked / for-sale domain page."
        home_text = next((p for p in text.split("\n") if p.startswith("[home]")), "")
        if PARKED_TEXT_RX.search(home_text[:3000]):
            return f"Its website ({host}) looks parked, expired or not yet built."
        # A blank page only counts once a real browser confirmed it (many live sites are JavaScript-only).
        if len(home_text) < 90 and web.get("pages", 0) <= 1 and not web.get("wayback") and web.get("rendered"):
            return f"Its website ({host}) is a blank page."
    return ""


# ---- the same practice listed twice (a move, or a stale duplicate) ----
STALE_MAX_MILES = 2.0
_NAME_NOISE = {"the", "inc", "llc", "pc", "dds", "dmd", "dvm", "ltd", "pllc"}
_STREET_IN_TEXT = re.compile(r"(\d{2,5})\s+(?:[nsew]\.?\s+)?([a-z]+)")  # "8258 E. Washington" -> ("8258", "washington")


def _name_key(name: str) -> str:
    return " ".join(t for t in re.findall(r"[a-z0-9]+", (name or "").lower()) if t not in _NAME_NOISE)


def _addr_key(addr: str) -> str:  # "8258 E. Washington St" -> "8258washington"
    m = re.match(r"\s*(\d{1,5})\s+(?:[NSEW]\.?\s+)?([A-Za-z]+)", addr or "")
    return (m.group(1) + m.group(2)).lower() if m else ""


def _miles(a: tuple, b: tuple) -> float:
    r = math.pi / 180
    h = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def stale_duplicates(rows: list[dict], texts: dict[str, str]) -> dict[str, str]:
    """id -> note for the older listing of a practice that appears twice (it moved, or one record is stale).

    A pair counts only when ALL hold: the phone number belongs to exactly two places (a chain's central number
    is shared by many, so those never qualify), the names match, they are within 2 miles, and the practice's own
    website text shows exactly one of the two street addresses. That address is kept; the other is the stale one.
    If the website shows both addresses, or neither, we cannot tell, and both stay."""
    by_phone: dict[str, list[dict]] = {}
    for r in rows:
        ph = re.sub(r"\D", "", r.get("phone") or "")[-10:]
        if len(ph) == 10 and r.get("lat") is not None:
            by_phone.setdefault(ph, []).append(r)
    out: dict[str, str] = {}
    for pair in by_phone.values():
        if len(pair) != 2:
            continue
        a, b = pair
        if _name_key(a["name"]) != _name_key(b["name"]) or _miles((a["lat"], a["lon"]), (b["lat"], b["lon"])) > STALE_MAX_MILES:
            continue
        text = (texts.get(a["id"], "") + " " + texts.get(b["id"], "")).lower()
        on_site = {num + word for num, word in _STREET_IN_TEXT.findall(text)}
        ina = bool(_addr_key(a["address"])) and _addr_key(a["address"]) in on_site
        inb = bool(_addr_key(b["address"])) and _addr_key(b["address"]) in on_site
        if ina == inb:
            continue
        keep, stale = (a, b) if ina else (b, a)
        out[stale["id"]] = (f"Probably an old or duplicate listing: same name and phone as the listing at {keep['address']}, "
                            f"which is the only address on the practice's website.")
    return out


# ---- why a website would not load ----
def _probe_one(host: str) -> tuple:
    """(kind, detail): dns | refused | timeout | ssl | http_404 | http_5xx | blocked | redirect_away | ok"""
    import httpx

    last = ("unknown", "")
    for scheme in ("https", "http"):
        try:
            with httpx.Client(follow_redirects=True, timeout=8, verify=True, headers={"User-Agent": "Mozilla/5.0 (compatible; pe-tracker-check)"}) as c:
                r = c.get(f"{scheme}://{host}/")
            final = (urlparse(str(r.url)).hostname or "").lower().removeprefix("www.")
            if r.status_code in (404, 410):
                return ("http_404", str(r.status_code))
            if r.status_code >= 500:
                last = ("http_5xx", str(r.status_code))
                continue
            if r.status_code in (401, 403, 429):
                return ("blocked", str(r.status_code))
            if final and final.split(".")[-2:] != host.removeprefix("www.").split(".")[-2:]:
                return ("redirect_away", final)
            return ("ok", str(r.status_code))
        except httpx.ConnectTimeout:
            last = ("timeout", "")
        except httpx.ReadTimeout:
            last = ("timeout", "")
        except httpx.ConnectError as e:
            msg = str(e).lower()
            if "name or service" in msg or "nodename" in msg or "getaddrinfo" in msg or "no address" in msg:
                return ("dns", "")
            last = ("refused", msg[:60])
        except Exception as e:
            msg = f"{type(e).__name__}: {e}".lower()
            last = ("ssl" if "ssl" in msg or "certificate" in msg else "error", msg[:80])
    return last


def probe(hosts: set[str]) -> dict[str, tuple]:
    """host -> (kind, detail), cached; used to tell a down site from a blocked one."""
    cache_path = paths.ensure(paths.SHARED) / "probe_cache.parquet"
    known = {h: (k, d) for h, k, d in pl.read_parquet(cache_path).iter_rows()} if cache_path.exists() else {}
    todo = [h for h in hosts if h and h not in known]
    if todo:
        with ThreadPoolExecutor(48) as ex:
            known.update(zip(todo, ex.map(_probe_one, todo)))
        pl.DataFrame({"host": list(known), "kind": [v[0] for v in known.values()], "detail": [v[1] for v in known.values()]}).write_parquet(cache_path)
    return known
