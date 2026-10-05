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
                       r"closed (?:its|our) doors|ceased operations|has ceased operating|we (?:have )?closed (?:our|the) (?:practice|clinic|office|doors)|"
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


def note(row: dict, web: dict | None, text: str, dns: dict[str, bool], registry_active: bool) -> str:
    """'' if nothing suggests the business closed, else a short plain-language reason."""
    if not web or not row.get("website"):
        return ""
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
