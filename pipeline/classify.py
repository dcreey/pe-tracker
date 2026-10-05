"""Decide, per facility, who owns it.

status (the thing the site filters on):
  pe           a name matches a *reviewed* (`reviewed: true`) entry in config/pe_firms.yaml with a sponsor
  possible_pe  unreviewed sponsor entry, or an owner/chain name that looks like an investment vehicle
  possible_parent  its website is shared by other locations (a possible chain), or its own legal/about pages name an entity (not on our chain list) that appears
               to own, operate or manage it; a lead to review, not a finding
  corporate    part of a known multi-facility chain, no PE sponsor established
  independent  checked and no chain/owner found. For scraped industries this is NOT proof:
               see `confidence`
  nonprofit    nonprofit or government operator
  unknown      not checked (no ownership source joined, or the website hasn't been scraped yet)

Every row also gets `evidence` (the plain-language reason) and `confidence`
(high: federal disclosure or a reviewed list; medium: chain match from scraped text or name;
low: absence of signals).
"""

import re
from urllib.parse import urlparse

import polars as pl
import yaml

from . import paths
from . import candidates, closure, licenses, nppes, relevance
from .names import slug
from .region import Region

HOME, HOME_NAME = "IL", "Illinois"  # set per region in run(); used for out-of-state checks and wording
STATUSES = ["pe", "possible_pe", "possible_parent", "local_group", "corporate", "employee_owned", "independent", "nonprofit", "unknown"]
CMS_ENRICHED = {"nursing_home", "dialysis", "hospice", "home_health"}  # the source itself tells us chain / owners
OWNER_FILE = {"hospice", "home_health"}  # ownership comes from PECOS owner records (no chain field)
SCRAPED = {"dentist", "veterinarian"}  # ownership comes from the practice's own website


def _load():
    cfg = yaml.safe_load((paths.CONFIG / "pe_firms.yaml").read_text())
    firms = [(re.compile(f["match"], re.I), f) for f in cfg["firms"]]
    weak = [re.compile(p, re.I) for p in cfg["investment_name_patterns"]]
    skip = [re.compile(p, re.I) for p in cfg["investment_name_exclusions"]]
    return firms, weak, skip


def _firm_result(hit: str, f: dict, confidence: str, via: str) -> dict:
    if f.get("reviewed") and (f.get("review") or {}).get("verdict") == "employee_owned":
        return {"status": "employee_owned", "parent": f["parent"], "pe_sponsor": None, "confidence": confidence,
                "evidence": f"{via} “{hit}” matches {f['parent']}, which a reviewer found to be employee-owned"}
    if f.get("sponsor") and f.get("reviewed"):
        return {"status": "pe", "parent": f["parent"], "pe_sponsor": f["sponsor"], "confidence": confidence,
                "evidence": f"{via} “{hit}” matches {f['parent']}, owned by {f['sponsor']}"}
    if f.get("sponsor"):  # unreviewed: never asserted as PE (see CLAUDE.md), surfaced for review
        return {"status": "possible_pe", "parent": f["parent"], "pe_sponsor": None, "confidence": "low",
                "evidence": f"{via} “{hit}” matches {f['parent']}, reportedly backed by {f['sponsor']}; sponsor not yet reviewed"}
    if f.get("suspected_pe"):  # believed PE-backed but the sponsor isn't identified yet
        return {"status": "possible_pe", "parent": f["parent"], "pe_sponsor": None, "confidence": "low",
                "evidence": f"{via} “{hit}” matches {f['parent']}, believed to be private equity-backed (sponsor not yet identified; unreviewed)"}
    return {"status": "corporate", "parent": f["parent"], "pe_sponsor": None, "confidence": confidence,
            "evidence": f"{via} “{hit}” matches the {f['parent']} chain"}


# A chain's name in a practice's page text only counts as ownership when the context says so. Many pages merely
# mention a chain as a referral or emergency partner ("emergency clinics: MedVet"), or in a bio ("came to us from
# Medvet"); those must not mark the practice as owned by it. Privacy and terms pages are written in the owner's voice,
# so a match there counts; elsewhere the match needs an ownership cue nearby and no referral cue.
_OWN_CUE = re.compile(r"owned|operated|managed|affiliat|subsidiary|part of|member of|brand of|supported by|powered by|"
                      r"partner(?:ed)? with|d/?b/?a|©|copyright|all rights reserved|dental support|management (?:company|services)|\bdso\b", re.I)
_REFERRAL_CUE = re.compile(r"emergenc|referr|recommend|after[- ]hours|connected us|came to us from|formerly|previously|"
                           r"worked (?:at|for|with)|trained (?:at|with)|residency|internship|transfusion", re.I)


def _text_hit(text: str, rx: re.Pattern):
    """First match of a chain pattern in the page text that reads as ownership, else None."""
    for m in rx.finditer(text):
        sec = text.rfind("\n[", 0, m.start())
        kind = text[sec + 2: text.find("]", sec + 2)] if sec >= 0 else (text[1: text.find("]")] if text.startswith("[") else "")
        if kind in ("privacy", "terms"):
            # Legal pages include the site footer ("In Case of Emergency: MedVet Dayton"), so a referral cue directly
            # beside the name still disqualifies it; farther away (the rest of the footer) does not.
            if not _REFERRAL_CUE.search(text[max(0, m.start() - 50): m.end() + 50]):
                return m
            continue
        ctx = text[max(0, m.start() - 120): m.end() + 120]
        if _OWN_CUE.search(ctx) and not _REFERRAL_CUE.search(ctx):
            return m
    return None


def _snippet(text: str, m: re.Match, pad: int = 90) -> str:
    return " ".join(text[max(0, m.start() - pad): m.end() + pad].split())


def classify_row(r: dict, web: dict | None, firms, weak, skip, national: dict, text: str = "", cands: list | None = None, shared: tuple | None = None, reg: dict | None = None) -> dict:
    res = _classify(r, web, firms, weak, skip, national, text, cands or [], shared, reg)
    res.setdefault("group_key", "")  # which group (shared website, registry parent, named company...) a status came from; known chains stay ""
    leads = [l.split("|", 1)[1] if re.match(r"^[A-Z]{2}\|", l) else l for l in (web.get("leads") or [])
             if not l.startswith(f"{HOME}|")] if web else []
    res["review_lead"] = " | ".join(leads[:3])[:300] if leads and res["status"] in ("independent", "unknown", "corporate", "possible_parent") else ""
    return res


def _classify(r: dict, web: dict | None, firms, weak, skip, national: dict, text: str, cands: list, shared: tuple | None = None, reg: dict | None = None) -> dict:
    names = [("CMS/source name", n) for n in [r["name"], r["chain"], *(o["name"] for o in r["owners"])] if n]
    if web and web["scrape_status"] in ("ok", "wayback"):
        names += [("Website text", n) for n in web["signals"]]
        for rx, f in firms:  # full legal/about page text, matched against the whole chain list
            m = _text_hit(text, rx) if text else None
            if m:
                return _firm_result(_snippet(text, m), f, "medium", "Website text")
    conf = "high" if r["industry"] in CMS_ENRICHED else "medium"
    for rx, f in firms:
        for via, n in names:
            if rx.search(n):
                return _firm_result(n[:100], f, conf if via == "CMS/source name" else "medium", via)
    if r["profit_status"] in ("nonprofit", "government"):
        return {"status": "nonprofit", "parent": r["chain"] or None, "pe_sponsor": None, "confidence": "high",
                "evidence": f"Listed as {r['profit_status']} by CMS"}
    for o in r["owners"]:  # owners' own filings with CMS: "I am a private equity company"
        # Only the private-equity flag counts: "investment firm" also covers passive index funds
        # (State Street, BlackRock) that appear as indirect owners of public companies.
        if "private_equity" in (o["flags"] or []):
            return {"status": "possible_pe", "parent": o["name"], "pe_sponsor": None, "confidence": "medium",
                    "evidence": f"Owner “{o['name']}” reports to CMS that it is a private equity company (self-reported; not reviewed)"}
    for _, n in names[1:] if r["industry"] in SCRAPED else names:
        if r["industry"] in CMS_ENRICHED and any(rx.search(n) for rx in weak) and not any(rx.search(n) for rx in skip):
            return {"status": "possible_pe", "parent": r["chain"] or n, "pe_sponsor": None, "confidence": "low",
                    "evidence": f"Owner “{n}” looks like an investment vehicle; not confirmed"}
    if r["industry"] in SCRAPED:
        if reg:
            hit = _registry(reg)
            if hit:
                return hit
        if shared:  # same website as other practices at different addresses: a multi-location group
            dom, n = shared
            return {"group_key": f"domain:{dom}", "status": "possible_parent", "parent": dom, "pe_sponsor": None, "confidence": "medium" if n >= 3 else "low",
                    "evidence": f"Shares the website {dom} with {n - 1} other location{'s' if n > 2 else ''}: possibly part of a chain or group (not on our chain list; unreviewed)"}
        if cands:  # a name we have never seen, but the practice's own legal pages tie it to the practice
            c = cands[0]
            n = c["places"]
            return {"group_key": f"cand:{slug(c['name'])}", "status": "possible_parent", "parent": c["name"], "pe_sponsor": None,
                    "confidence": "medium" if c["strength"] == "strong" and n >= 2 else "low",
                    "evidence": f"Practice pages say “{c['snippet']}”: possible outside owner “{c['name']}” (named on {n} practice{'s' if n != 1 else ''}; not on our chain list, unreviewed)"}
        if web and web["scrape_status"] in ("ok", "wayback"):
            # A link to a known chain's website is only a lead: practices link to their emergency or
            # specialty referral hospitals (BLVD Vet links MedVet and Veterinary Emergency Group).
            for dom in web["link_domains"]:
                for rx, f in firms:
                    if rx.search(dom):
                        return {"status": "possible_parent", "parent": dom, "pe_sponsor": None, "confidence": "low",
                                "evidence": f"Its website links to {dom} ({f['parent']}), which may be an owner or parent, or only a referral partner; not confirmed"}
            return {"status": "independent", "parent": None, "pe_sponsor": None, "confidence": "low",
                    "evidence": f"Checked {web['pages']} website page(s): no known chain or owner named. Not proof of independence."}
        why = {"robots_blocked": "website disallows automated access", "failed": "website could not be fetched"}.get(web["scrape_status"] if web else "", "website not checked yet" if r["website"] else "no website listed")
        no_site = "No website. " if not r["website"] else "Its website could not be read. "
        if reg:  # no website to read, but the national provider registry has something to say
            if reg["kind"] == "solo":
                return {"status": "independent", "parent": None, "pe_sponsor": None, "confidence": "low",
                        "evidence": f"{no_site}Registered in the national provider registry (NPI {reg['npi']}) as an individual practitioner with no parent organization. Not proof of independence."}
            return {"status": "independent", "parent": None, "pe_sponsor": None, "confidence": "low",
                    "evidence": f"{no_site}Registry record (NPI {reg['npi']}) shows a stand-alone practice: no parent organization, in-state mailing address, official not shared with other practices. Not proof of independence."}
        return {"status": "unknown", "parent": None, "pe_sponsor": None, "confidence": "low", "evidence": f"Ownership unknown: {why}"}
    if r["industry"] in OWNER_FILE:
        if not r["ownership_known"]:
            return {"status": "unknown", "parent": None, "pe_sponsor": None, "confidence": "low",
                    "evidence": "Not found in CMS's owner records (PECOS)"}
        multi = [(national.get((r["industry"], slug(o["name"])), 0), o["name"]) for o in r["owners"] if o["role"] == "owner"]
        n, name = max(multi, default=(0, ""))
        if n >= 2:
            return {"status": "corporate", "parent": name, "pe_sponsor": None, "confidence": "high",
                    "evidence": f"Owned by {name}, which CMS lists as an owner of {n} {r['industry'].replace('_', ' ')} providers nationwide"}
        return {"status": "independent", "parent": None, "pe_sponsor": None, "confidence": "high",
                "evidence": "CMS owner records show no organization that owns other providers of this type"}
    if r["chain"]:
        return {"status": "corporate", "parent": r["chain"], "pe_sponsor": None, "confidence": "high",
                "evidence": f"Part of the {r['chain']} chain per CMS"}
    return {"status": "independent", "parent": None, "pe_sponsor": None, "confidence": "high",
            "evidence": "No chain affiliation in CMS data"}


def _registry(reg: dict) -> dict | None:
    """Group signals from the NPI registry. The authorized official is a person, so only counts and
    the official's title are shown, never the name."""
    if reg["kind"] != "org":
        return None
    npi = reg["npi"]
    if reg["parent"] and reg["parent_n"] >= 2:
        return {"group_key": f"npiparent:{reg['parent'].upper()}", "status": "possible_parent", "parent": reg["parent"].title(), "pe_sponsor": None, "confidence": "medium",
                "evidence": f"Registry (NPI {npi}) lists this practice as part of “{reg['parent']}”, which has {reg['parent_n']} {HOME_NAME} dental registrations; unreviewed"}
    if reg.get("affiliation"):
        return {"group_key": f"affil:{reg['affiliation'].upper()}", "status": "possible_parent", "parent": reg["affiliation"].title(), "pe_sponsor": None, "confidence": "medium",
                "evidence": f"Registry (NPI {npi}) lists an affiliation with “{reg['affiliation']}”; unreviewed"}
    if reg.get("primary_state") and reg["primary_state"] != HOME and reg.get("il_n", 0) >= 2:
        return {"status": "possible_parent", "parent": f"Out-of-state registrant ({reg['primary_state']})", "pe_sponsor": None, "confidence": "medium",
                "evidence": f"Registry (NPI {npi}): the registrant is based in {reg['primary_state']} and lists {reg['il_n']} {HOME_NAME} practice locations (a multi-state group); unreviewed"}
    if reg["mail_state"] and reg["mail_state"] != HOME:
        return {"status": "possible_parent", "parent": f"Out-of-state mailing address ({reg['mail_city'].title()}, {reg['mail_state']})", "pe_sponsor": None,
                "confidence": "low" if reg["mail_n"] < 3 else "medium",
                "evidence": f"Registry (NPI {npi}) gives a mailing address in {reg['mail_city'].title()}, {reg['mail_state']}"
                            + (f", shared by {reg['mail_n']} {HOME_NAME} practices" if reg["mail_n"] >= 2 else "") + ": a possible corporate office; unreviewed"}
    if reg.get("ep_domain") and reg["ep_domain"].lower() not in candidates.FREE_MAIL:  # a shared free-mail address is not an owner
        return {"group_key": f"ep:{reg['ep_domain']}", "status": "possible_parent", "parent": f"Shared registry messaging domain ({reg['ep_domain']})", "pe_sponsor": None, "confidence": "low",
                "evidence": f"Registry (NPI {npi}): its secure-messaging address is on {reg['ep_domain']}, shared by {reg['ep_n']} dental registrations (a group, or a shared software vendor); unreviewed"}
    owner_like = re.search(r"owner|dentist|dds|dmd|president|ceo|partner|member|principal|doctor|\bmd\b|secretary|treasurer", reg["ao_title"] or "", re.I)
    # An owner running 3-9 offices signs for all of them: that's a local group. Staff signing for
    # many practices (manager, coordinator) or any group of 10+ points to a management company.
    if reg["ao_n"] >= 10 or (reg["ao_n"] >= 3 and not owner_like):
        title = (reg["ao_title"] or "an official").title()
        return {"group_key": f"ao:{reg.get('ao_key', '')}" if reg.get("ao_key") else "", "status": "possible_parent", "parent": f"Shared registry official ({reg['ao_n']} practices)", "pe_sponsor": None, "confidence": "low",
                "evidence": f"Registry (NPI {npi}): the authorized official ({title}) is the same person for {reg['ao_n']} {HOME_NAME} dental practices, so these form a group (could be locally owned); unreviewed"}
    return None


def peer_regions(region: Region):
    """Staged folders of the other regions (states) already collected."""
    return [d for d in paths.STAGED.iterdir() if d.is_dir() and not d.name.startswith("_") and d.name != region.id]


def registrable(website: str) -> str:
    """vippetcare.com from locations.petvet.vippetcare.com/x (last two labels; fine for .com/.net/.org)."""
    host = (urlparse(website if website.startswith("http") else f"https://{website}").hostname or "").lower().removeprefix("www.")
    labels = host.split(".")
    return ".".join(labels[-2:]) if len(labels) >= 2 else host


def domain_groups(df, web: dict, peers=None) -> dict[str, tuple[str, int]]:
    """id -> (shared domain, locations) for dentists/vets whose website (or the site it redirects to) is
    used by 2+ practices at different street addresses, excluding platform domains."""
    cfg = yaml.safe_load((paths.CONFIG / "web_platforms.yaml").read_text())
    skip, tlds, minloc = set(cfg["platforms"]), set(cfg["tlds"]), cfg["min_locations"]
    sites: dict[str, set[str]] = {}
    per_row: dict[str, set[str]] = {}
    industry_of = dict(df.select("id", "industry").iter_rows())
    mine = set(industry_of)
    if peers is not None and peers.height:  # websites used by practices in other states count as locations too
        df = pl.concat([df.select("id", "industry", "website", "address", "zip"), peers.select("id", "industry", "website", "address", "zip")]).unique(subset="id")
        industry_of = dict(df.select("id", "industry").iter_rows())
    for r in df.filter(pl.col("industry").is_in(list(SCRAPED)) & (pl.col("website") != "")).iter_rows(named=True):
        doms = {registrable(r["website"])}
        w = web.get(r["id"])
        if w and w.get("final_host"):
            doms.add(registrable(w["final_host"]))
        doms = {d for d in doms if d and d not in skip and d.rsplit(".", 1)[-1] not in tlds}
        per_row[r["id"]] = doms
        for d in doms:  # a location is a distinct street address, so duplicate listings don't count
            sites.setdefault(d, set()).add(re.sub(r"\W+", "", f"{r['address']}{r['zip']}".lower()))
    out = {}
    for i, doms in per_row.items():
        if i not in mine:
            continue
        best = max(((d, len(sites[d])) for d in doms), key=lambda x: x[1], default=None)
        if best and best[1] >= minloc[industry_of[i]]:
            out[i] = best
    return out


def inherit_from_neighbors(df, res: list[dict]) -> int:
    """An 'unknown' place at the same phone or street address as a flagged place (chain, PE, possible
    parent) is very likely the same organization (a second listing, a sister office). It picks up the
    neighbor's lead, marked as inherited."""
    flagged = {"pe", "possible_pe", "possible_parent", "corporate"}
    rows = df.select("id", "name", "phone", "address", "zip", "industry").to_dicts()

    def keys(r):
        k = [f"a:{re.sub(r'\W+', '', (r['address'] + r['zip']).lower())}"]
        ph = re.sub(r"\D", "", r["phone"] or "")[-10:]
        return k + ([f"p:{ph}"] if len(ph) == 10 else [])

    index: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        if r["industry"] in SCRAPED:
            for k in keys(r):
                index.setdefault(k, []).append(i)
    n = 0
    for i, r in enumerate(rows):
        if res[i]["status"] != "unknown" or r["industry"] not in SCRAPED:
            continue
        for k in keys(r):
            nb = next((j for j in index.get(k, []) if j != i and res[j]["status"] in flagged), None)
            if nb is not None:
                what = "phone number" if k.startswith("p:") else "street address"
                res[i] = {"group_key": res[nb].get("group_key", ""), "status": "possible_parent", "parent": res[nb]["parent"], "pe_sponsor": None, "confidence": "low",
                          "evidence": f"Same {what} as “{rows[nb]['name']}”, which is flagged ({res[nb]['status'].replace('_', ' ')}: {res[nb]['evidence'][:140]}); inherited, unreviewed",
                          "review_lead": ""}
                n += 1
                break
    print(f"  inherited a lead from a neighbor: {n} places")
    return n


def find_candidates(df, texts: dict, firms, region: Region) -> dict[str, list[dict]]:
    """Outside-owner candidates per place, from legal/about text. Everything found is saved to
    web_candidates.parquet; only plausible ones (not vendors, not ubiquitous) are returned to flag."""
    if not texts:
        return {}
    vendor_rx = candidates.vendor_rx()
    names = dict(df.select("id", "name").iter_rows())
    sites = dict(df.select("id", "website").iter_rows())
    per = {i: candidates.extract(t, names.get(i, ""), vendor_rx, sites.get(i, ""), HOME) for i, t in texts.items()}
    freq = candidates.frequency({i: [c for c in cs if not c["vendor"] and c["strength"] != "weak"] for i, cs in per.items()})
    for other in peer_regions(region):  # a name used by practices in other states counts too
        f = other / "web_candidates.parquet"
        if f.exists():
            for slug_, n in pl.read_parquet(f).filter(~pl.col("vendor") & (pl.col("strength") != "weak")).group_by("slug").agg(pl.col("id").n_unique()).iter_rows():
                freq[slug_] += n
    rows, flagged = [], {}
    for i, cs in per.items():
        for c in cs:
            s = slug(c["name"])
            on_list = any(rx.search(c["name"]) for rx, _ in firms)
            common = freq[s] >= candidates.COMMON_AT
            rows.append({"id": i, "name": c["name"], "slug": s, "strength": c["strength"], "snippet": c["snippet"],
                         "vendor": c["vendor"], "common": common, "places": freq[s], "on_chain_list": on_list})
            if not c["vendor"] and not common and c["strength"] != "weak":
                flagged.setdefault(i, []).append({**c, "places": freq[s]})
    schema = {"id": pl.String, "name": pl.String, "slug": pl.String, "strength": pl.String, "snippet": pl.String,
              "vendor": pl.Boolean, "common": pl.Boolean, "places": pl.Int64, "on_chain_list": pl.Boolean}
    pl.DataFrame(rows, schema=schema).write_parquet(region.staged / "web_candidates.parquet")
    for cs in flagged.values():  # strongest cue first, then the name that appears on the most practices
        cs.sort(key=lambda c: (c["strength"] != "strong", -c["places"]))
    print(f"  outside-owner candidates: {len(rows)} saved, {len(flagged)} practices flagged")
    return flagged


def run(region: Region) -> None:
    global HOME, HOME_NAME
    HOME, HOME_NAME = region.state, region.name
    path = region.staged / "facilities.parquet"
    df = pl.read_parquet(path)
    # Classification must start from the full list every time: bring back what an earlier run removed,
    # and drop earlier classification columns, so reruns (and rule changes) are idempotent.
    df = df.drop([c for c in ("status", "parent", "pe_sponsor", "evidence", "confidence", "review_lead", "closure_note", "group_key") if c in df.columns])
    ex_path = region.staged / "excluded.parquet"
    if ex_path.exists():
        back = pl.read_parquet(ex_path).drop("excluded_reason", strict=False)
        back = back.drop([c for c in back.columns if c not in df.columns])
        df = pl.concat([df, back.select([c for c in df.columns if c in back.columns])], how="diagonal").unique(subset="id", keep="first", maintain_order=True)
    web_path = region.staged / "web_signals.parquet"
    web = {r["id"]: r for r in pl.read_parquet(web_path).iter_rows(named=True)} if web_path.exists() else {}
    firms, weak, skip = _load()
    nat = pl.read_parquet(paths.SHARED / "owner_national.parquet")
    national = {(i, k): n for i, k, n in nat.iter_rows()}
    tx_path = region.staged / "web_texts.parquet"
    texts = dict(pl.read_parquet(tx_path).iter_rows()) if tx_path.exists() else {}
    # Drop places that are not really clinics (puppy sellers, labs, groomers...); kept with their reason for tuning.
    protect = re.compile("|".join(f"(?:{rx.pattern})" for rx, _ in firms), re.I)
    df, excluded = relevance.filter_places(df, {i: t for i, t in texts.items()}, protect)
    excluded.write_parquet(region.staged / "excluded.parquet")
    print(f"  removed {excluded.height} non-clinic listings: " + ", ".join(f"{r} {n}" for r, n in excluded.group_by("excluded_reason").len().iter_rows()) if excluded.height else "  removed 0 non-clinic listings")
    stale = closure.stale_duplicates([r for r in df.iter_rows(named=True) if r["industry"] in SCRAPED], texts)
    print(f"  old/duplicate listings (same phone + name, website shows one address): {len(stale)}")
    regs = {}
    if (paths.SHARED / f"nppes_{region.id}_dental.parquet").exists():
        regs = nppes.match_places(df.filter(pl.col("industry") == "dentist"), pl.read_parquet(paths.SHARED / f"nppes_{region.id}_dental.parquet"), region.id)
        print(f"  NPI registry matches: {len(regs)} dentist places")
    cands = find_candidates(df, texts, firms, region)
    peers = [pl.read_parquet(d / "facilities.parquet").select("id", "industry", "website", "address", "zip")
             for d in peer_regions(region) if (d / "facilities.parquet").exists()]
    shared = domain_groups(df.filter(~pl.col("id").is_in(list(stale))), web, pl.concat(peers) if peers else None)
    print(f"  shared-domain practices: {len(shared)}")
    res = [classify_row(r, web.get(r["id"]), firms, weak, skip, national, texts.get(r["id"], ""), cands.get(r["id"]), shared.get(r["id"]), regs.get(r["id"])) for r in df.iter_rows(named=True)]
    inherit_from_neighbors(df, res)
    # Possibly closed: only dentists and vets (CMS lists are current). See closure.py for the rules.
    scraped_rows = [r for r in df.iter_rows(named=True)]
    dns = closure.dns_dead({closure._host(r["website"]) for r in scraped_rows
                            if r["industry"] in SCRAPED and r["website"] and (web.get(r["id"]) or {}).get("scrape_status") == "failed"})
    lic = licenses.load() if region.state == "IL" else {}
    addr = licenses.address_index(region.id, lic) if lic else {}
    for r, out in zip(scraped_rows, res):
        w, tx = web.get(r["id"]), texts.get(r["id"], "")
        scraped = r["industry"] in SCRAPED
        out["closure_note"] = (closure.note(r, w, tx, dns, r["id"] in regs) or licenses.lapsed_note(r, lic) or licenses.address_note({**r, "status": out["status"]}, addr) or stale.get(r["id"], "")) if scraped else ""
        out["site_note"] = closure.site_note(r, w, tx, dns, r["id"] in regs) if scraped else ""
    print(f"  possibly closed: {sum(1 for o in res if o['closure_note'])} places"
          f" ({sum(1 for o in res if o['closure_note'].startswith(('Listed under', 'The national provider')))} from a lapsed Illinois license); website notes: {sum(1 for o in res if o['site_note'])}")
    new = ["status", "parent", "pe_sponsor", "evidence", "confidence", "review_lead", "closure_note", "site_note", "group_key"]
    df = df.select([c for c in df.columns if c not in new]).hstack(pl.DataFrame(res, schema={c: pl.String for c in new}))
    df.write_parquet(path)
    print(df.group_by("industry", "status").len().sort("industry", "status"))
