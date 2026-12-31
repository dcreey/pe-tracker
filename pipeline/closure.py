import functools
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import polars as pl
import yaml

from . import geocode, paths
from .nppes import digits

CLOSED_RX = re.compile(r"permanently closed|has permanently closed|we (?:have )?permanently closed|no longer in business|out of business|"
                       r"closed our doors|ceased operations|has ceased operating|we (?:have )?closed (?:our|the) (?:practice|clinic|office|doors)|"
                       r"this (?:practice|clinic|location|office) (?:is|has been) (?:now )?closed", re.I)
PARKED_TEXT_RX = re.compile(r"domain (?:is )?(?:for sale|may be for sale|has expired)|buy this domain|this domain (?:is parked|has expired)|"
                            r"hugedomains|sedoparking|account suspended|website (?:is )?(?:expired|suspended)|coming soon", re.I)
PARKED_PATH_RX = re.compile(r"^/(?:lander|parking|parked|domain[-_]?for[-_]?sale|forsale|sale)\b", re.I)
PARKED_HOST_RX = re.compile(r"hugedomains|sedo\.|dan\.com|afternic|bodis|parkingcrew|above\.com|domainsponsor", re.I)
_RELATED_RX = re.compile(r"dental|dentist|orthodont|periodon|endodont|oral surg|teeth|tooth|smile|veterinar|\bvet\b|animal|\bpets?\b|canine|feline|kennel|clinic|hospital|patients?", re.I)
STALE_MAX_MILES = 2.0
_NAME_NOISE = {"the", "inc", "llc", "pc", "dds", "dmd", "dvm", "ltd", "pllc"}
_STREET_IN_TEXT = re.compile(r"(\d{2,5})\s+(?:[nsew]\.?\s+)?([a-z]+)")


def _host(website: str) -> str:
    return (urlparse(website if website.startswith("http") else f"https://{website}").hostname or "").lower().removeprefix("www.")


def _root(h: str) -> str:
    return ".".join((h or "").lower().removeprefix("www.").split(".")[-2:])


@functools.lru_cache(maxsize=4)
def _defunct_for(config_dir) -> tuple:
    return tuple((re.compile(d["match"], re.I), d["note"]) for d in yaml.safe_load((config_dir / "defunct_chains.yaml").read_text())["defunct"])


@functools.lru_cache(maxsize=4)
def _platforms_for(config_dir) -> frozenset[str]:
    return frozenset(yaml.safe_load((config_dir / "web_platforms.yaml").read_text())["platforms"])


def dns_dead(hosts: set[str]) -> dict[str, bool]:
    cache_path = paths.ensure(paths.SHARED) / "dns_cache.parquet"
    known = dict(pl.read_parquet(cache_path).iter_rows()) if cache_path.exists() else {}
    if todo := [h for h in hosts if h and h not in known]:
        socket.setdefaulttimeout(5)

        def dead(h):
            for port in (443, 80):
                try:
                    socket.getaddrinfo(h, port)
                    return False
                except Exception:
                    pass
            return True

        with ThreadPoolExecutor(64) as ex:
            known.update(zip(todo, ex.map(dead, todo)))
        pl.DataFrame({"host": list(known), "dead": list(known.values())}).write_parquet(cache_path)
    return known


def site_note(row: dict, web: dict | None, text: str, dns: dict[str, bool], registry_active: bool) -> str:
    if not web or not row.get("website") or _root(host := _host(row["website"])) in _platforms_for(paths.CONFIG):
        return ""
    if web["scrape_status"] == "failed" and dns.get(host) and registry_active:
        return f"Its website ({host}) no longer exists, but the national provider registry still lists the practice. It may have a new site."
    final = (web.get("final_host") or "").lower().removeprefix("www.")
    if web["scrape_status"] == "ok" and final and _root(final) != _root(host):
        return f"Its website ({host}) now redirects to {final}. The practice may have been renamed, merged or sold."
    return ""


def note(row: dict, web: dict | None, text: str, dns: dict[str, bool], registry_active: bool) -> str:
    for rx, why in _defunct_for(paths.CONFIG):
        if rx.search(row["name"] or "") or rx.search(row.get("website") or ""):
            return why
    if not web or not row.get("website") or _root(host := _host(row["website"])) in _platforms_for(paths.CONFIG):
        return ""
    status = web["scrape_status"]
    home_text = next((p for p in text.split("\n") if p.startswith("[home]")), "")
    final = (web.get("final_host") or "").lower().removeprefix("www.")
    if status == "ok" and final and _root(final) != _root(host) and len(home_text) > 200 and not _RELATED_RX.search(home_text[:4000]):
        return f"Its website ({host}) now redirects to {final}, an unrelated site."
    if status in ("ok", "wayback") and text:
        home_about = "\n".join(p for p in text.split("\n") if p.startswith(("[home]", "[about]")))
        if m := CLOSED_RX.search(home_about):
            return f"Its own website says: “…{' '.join(home_about[max(0, m.start() - 60): m.end() + 60].split())}…”"
    if registry_active:  # active NPI record outweighs a dead/parked website
        return ""
    if status == "failed" and dns.get(host):
        return f"Its website ({host}) no longer exists."
    if status == "ok" and (home_url := web.get("home_url") or ""):
        u = urlparse(home_url)
        if PARKED_PATH_RX.search(u.path or "") or PARKED_HOST_RX.search(u.netloc or ""):
            return f"Its website ({host}) is a parked / for-sale domain page."
        if PARKED_TEXT_RX.search(home_text[:3000]):
            return f"Its website ({host}) looks parked, expired or not yet built."
        if len(home_text) < 90 and web.get("pages", 0) <= 1 and not web.get("wayback") and web.get("rendered"):
            return f"Its website ({host}) is a blank page."
    return ""


def _name_key(name: str) -> str:
    return " ".join(t for t in re.findall(r"[a-z0-9]+", (name or "").lower()) if t not in _NAME_NOISE)


def _addr_key(addr: str) -> str:
    m = re.match(r"\s*(\d{1,5})\s+(?:[NSEW]\.?\s+)?([A-Za-z]+)", addr or "")
    return (m.group(1) + m.group(2)).lower() if m else ""


def stale_duplicates(rows: list[dict], texts: dict[str, str]) -> dict[str, str]:
    by_phone: dict[str, list[dict]] = {}
    for r in rows:
        if len(ph := digits(r.get("phone"))) == 10 and r.get("lat") is not None:
            by_phone.setdefault(ph, []).append(r)
    out: dict[str, str] = {}
    for pair in by_phone.values():
        if len(pair) != 2:
            continue
        a, b = pair
        if _name_key(a["name"]) != _name_key(b["name"]) or geocode.miles(a["lat"], a["lon"], b["lat"], b["lon"]) > STALE_MAX_MILES:
            continue
        on_site = {num + word for num, word in _STREET_IN_TEXT.findall((texts.get(a["id"], "") + " " + texts.get(b["id"], "")).lower())}
        ina, inb = bool(_addr_key(a["address"])) and _addr_key(a["address"]) in on_site, bool(_addr_key(b["address"])) and _addr_key(b["address"]) in on_site
        if ina != inb:
            keep, stale = (a, b) if ina else (b, a)
            out[stale["id"]] = (f"Probably an old or duplicate listing: same name and phone as the listing at {keep['address']}, "
                                f"which is the only address on the practice's website.")
    return out


def _probe_one(host: str) -> tuple:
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
            if final and _root(final) != _root(host):
                return ("redirect_away", final)
            return ("ok", str(r.status_code))
        except (httpx.ConnectTimeout, httpx.ReadTimeout):
            last = ("timeout", "")
        except httpx.ConnectError as e:
            msg = str(e).lower()
            if any(k in msg for k in ("name or service", "nodename", "getaddrinfo", "no address")):
                return ("dns", "")
            last = ("refused", msg[:60])
        except Exception as e:
            msg = f"{type(e).__name__}: {e}".lower()
            last = ("ssl" if "ssl" in msg or "certificate" in msg else "error", msg[:80])
    return last


def probe(hosts: set[str]) -> dict[str, tuple]:
    cache_path = paths.ensure(paths.SHARED) / "probe_cache.parquet"
    known = {h: (k, d) for h, k, d in pl.read_parquet(cache_path).iter_rows()} if cache_path.exists() else {}
    if todo := [h for h in hosts if h and h not in known]:
        with ThreadPoolExecutor(48) as ex:
            known.update(zip(todo, ex.map(_probe_one, todo)))
        pl.DataFrame({"host": list(known), "kind": [v[0] for v in known.values()], "detail": [v[1] for v in known.values()]}).write_parquet(cache_path)
    return known
