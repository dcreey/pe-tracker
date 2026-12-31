import re

import polars as pl

from . import candidates, closure, licenses, nppes, paths, relevance
from .names import slug
from .region import Region

HOME, HOME_NAME = "IL", "Illinois"
STATUSES = ["pe", "possible_pe", "possible_parent", "local_group", "corporate", "employee_owned", "independent", "nonprofit", "unknown"]
CLASSIFY_COLS = ("status", "parent", "pe_sponsor", "evidence", "confidence", "review_lead", "closure_note", "site_note", "group_key")
CMS_ENRICHED = {"nursing_home", "dialysis", "hospice", "home_health"}
OWNER_FILE = {"hospice", "home_health"}
SCRAPED = {"dentist", "veterinarian"}
_OWN_CUE = re.compile(r"owned|operated|managed|affiliat|subsidiary|part of|member of|brand of|supported by|powered by|"
                      r"partner(?:ed)? with|d/?b/?a|©|copyright|all rights reserved|dental support|management (?:company|services)|\bdso\b", re.I)
_REFERRAL_CUE = re.compile(r"emergenc|referr|recommend|after[- ]hours|connected us|came to us from|formerly|previously|"
                           r"worked (?:at|for|with)|trained (?:at|with)|residency|internship|transfusion", re.I)


def _res(status: str, evidence: str, parent=None, confidence: str = "low", pe_sponsor=None, group_key: str = "") -> dict:
    return {"status": status, "parent": parent, "pe_sponsor": pe_sponsor, "confidence": confidence, "evidence": evidence, "group_key": group_key}


def _load():
    c = paths.cfg("pe_firms.yaml")
    return ([(re.compile(f["match"], re.I), f) for f in c["firms"]],
            [re.compile(p, re.I) for p in c["investment_name_patterns"]],
            [re.compile(p, re.I) for p in c["investment_name_exclusions"]])


def _firm_result(hit: str, f: dict, confidence: str, via: str) -> dict:
    p = f["parent"]
    if f.get("reviewed") and (f.get("review") or {}).get("verdict") == "employee_owned":
        return _res("employee_owned", f"{via} “{hit}” matches {p}, which a reviewer found to be employee-owned", p, confidence)
    if f.get("sponsor") and f.get("reviewed"):
        return _res("pe", f"{via} “{hit}” matches {p}, owned by {f['sponsor']}", p, confidence, f["sponsor"])
    if f.get("sponsor"):  # unreviewed sponsor never asserted as PE
        return _res("possible_pe", f"{via} “{hit}” matches {p}, reportedly backed by {f['sponsor']}; sponsor not yet reviewed", p)
    if f.get("suspected_pe"):
        return _res("possible_pe", f"{via} “{hit}” matches {p}, believed to be private equity-backed (sponsor not yet identified; unreviewed)", p)
    return _res("corporate", f"{via} “{hit}” matches the {p} chain", p, confidence)


def _text_hit(text: str, rx: re.Pattern):
    for m in rx.finditer(text):
        sec = text.rfind("\n[", 0, m.start())
        kind = text[sec + 2: text.find("]", sec + 2)] if sec >= 0 else (text[1: text.find("]")] if text.startswith("[") else "")
        if kind in ("privacy", "terms"):
            if not _REFERRAL_CUE.search(text[max(0, m.start() - 50): m.end() + 50]):
                return m
        else:
            ctx = text[max(0, m.start() - 120): m.end() + 120]
            if _OWN_CUE.search(ctx) and not _REFERRAL_CUE.search(ctx):
                return m
    return None


def classify_row(r: dict, web: dict | None, firms, weak, skip, national: dict, text: str = "", cands: list | None = None, shared: tuple | None = None, reg: dict | None = None) -> dict:
    res = _classify(r, web, firms, weak, skip, national, text, cands or [], shared, reg)
    leads = [l.split("|", 1)[1] if re.match(r"^[A-Z]{2}\|", l) else l for l in (web.get("leads") or []) if not l.startswith(f"{HOME}|")] if web else []
    res["review_lead"] = " | ".join(leads[:3])[:300] if leads and res["status"] in ("independent", "unknown", "corporate", "possible_parent") else ""
    return res


def _classify(r: dict, web: dict | None, firms, weak, skip, national: dict, text: str, cands: list, shared: tuple | None = None, reg: dict | None = None) -> dict:
    names = [("CMS/source name", n) for n in [r["name"], r["chain"], *(o["name"] for o in r["owners"])] if n]
    loaded = bool(web and web["scrape_status"] in ("ok", "wayback"))
    if loaded:
        names += [("Website text", n) for n in web["signals"]]
        for rx, f in firms:
            if text and (m := _text_hit(text, rx)):
                return _firm_result(" ".join(text[max(0, m.start() - 90): m.end() + 90].split()), f, "medium", "Website text")
    conf = "high" if r["industry"] in CMS_ENRICHED else "medium"
    for rx, f in firms:
        for via, n in names:
            if rx.search(n):
                return _firm_result(n[:100], f, conf if via == "CMS/source name" else "medium", via)
    if r["profit_status"] in ("nonprofit", "government"):
        return _res("nonprofit", f"Listed as {r['profit_status']} by CMS", r["chain"] or None, "high")
    for o in r["owners"]:
        if "private_equity" in (o["flags"] or []):  # ignore "investment_firm" (also matches index funds)
            return _res("possible_pe", f"Owner “{o['name']}” reports to CMS that it is a private equity company (self-reported; not reviewed)", o["name"], "medium")
    if r["industry"] in CMS_ENRICHED:
        for _, n in names:
            if any(rx.search(n) for rx in weak) and not any(rx.search(n) for rx in skip):
                return _res("possible_pe", f"Owner “{n}” looks like an investment vehicle; not confirmed", r["chain"] or n)
    if r["industry"] in SCRAPED:
        if reg and (hit := _registry(reg)):
            return hit
        if shared:
            dom, n = shared
            return _res("possible_parent", f"Shares the website {dom} with {n - 1} other location{'s' if n > 2 else ''}: possibly part of a chain or group (not on our chain list; unreviewed)",
                        dom, "medium" if n >= 3 else "low", group_key=f"domain:{dom}")
        if cands:
            c = cands[0]
            return _res("possible_parent", f"Practice pages say “{c['snippet']}”: possible outside owner “{c['name']}” (named on {c['places']} practice{'s' if c['places'] != 1 else ''}; not on our chain list, unreviewed)",
                        c["name"], "medium" if c["strength"] == "strong" and c["places"] >= 2 else "low", group_key=f"cand:{slug(c['name'])}")
        if loaded:
            for dom in web["link_domains"]:
                for rx, f in firms:
                    if rx.search(dom):
                        return _res("possible_parent", f"Its website links to {dom} ({f['parent']}), which may be an owner or parent, or only a referral partner; not confirmed", dom)
            return _res("independent", f"Checked {web['pages']} website page(s): no known chain or owner named. Not proof of independence.")
        no_site = "No website. " if not r["website"] else "Its website could not be read. "
        if reg:
            msg = (f"Registered in the national provider registry (NPI {reg['npi']}) as an individual practitioner with no parent organization."
                   if reg["kind"] == "solo" else f"Registry record (NPI {reg['npi']}) shows a stand-alone practice: no parent organization, in-state mailing address, official not shared with other practices.")
            return _res("independent", f"{no_site}{msg} Not proof of independence.")
        why = {"robots_blocked": "website disallows automated access", "failed": "website could not be fetched"}.get(
            web["scrape_status"] if web else "", "website not checked yet" if r["website"] else "no website listed")
        return _res("unknown", f"Ownership unknown: {why}")
    if r["industry"] in OWNER_FILE:
        if not r["ownership_known"]:
            return _res("unknown", "Not found in CMS's owner records (PECOS)")
        n, name = max(((national.get((r["industry"], slug(o["name"])), 0), o["name"]) for o in r["owners"] if o["role"] == "owner"), default=(0, ""))
        if n >= 2:
            return _res("corporate", f"Owned by {name}, which CMS lists as an owner of {n} {r['industry'].replace('_', ' ')} providers nationwide", name, "high")
        return _res("independent", "CMS owner records show no organization that owns other providers of this type", confidence="high")
    if r["chain"]:
        return _res("corporate", f"Part of the {r['chain']} chain per CMS", r["chain"], "high")
    return _res("independent", "No chain affiliation in CMS data", confidence="high")


def _registry(reg: dict) -> dict | None:
    if reg["kind"] != "org":
        return None
    npi = reg["npi"]
    if reg["parent"] and reg["parent_n"] >= 2:
        return _res("possible_parent", f"Registry (NPI {npi}) lists this practice as part of “{reg['parent']}”, which has {reg['parent_n']} {HOME_NAME} dental registrations; unreviewed",
                    reg["parent"].title(), "medium", group_key=f"npiparent:{reg['parent'].upper()}")
    if reg.get("affiliation"):
        return _res("possible_parent", f"Registry (NPI {npi}) lists an affiliation with “{reg['affiliation']}”; unreviewed",
                    reg["affiliation"].title(), "medium", group_key=f"affil:{reg['affiliation'].upper()}")
    if reg.get("primary_state") and reg["primary_state"] != HOME and reg.get("il_n", 0) >= 2:
        return _res("possible_parent", f"Registry (NPI {npi}): the registrant is based in {reg['primary_state']} and lists {reg['il_n']} {HOME_NAME} practice locations (a multi-state group); unreviewed",
                    f"Out-of-state registrant ({reg['primary_state']})", "medium")
    if reg["mail_state"] and reg["mail_state"] != HOME:
        where = f"{reg['mail_city'].title()}, {reg['mail_state']}"
        return _res("possible_parent", f"Registry (NPI {npi}) gives a mailing address in {where}"
                    + (f", shared by {reg['mail_n']} {HOME_NAME} practices" if reg["mail_n"] >= 2 else "") + ": a possible corporate office; unreviewed",
                    f"Out-of-state mailing address ({where})", "low" if reg["mail_n"] < 3 else "medium")
    if reg.get("ep_domain") and reg["ep_domain"].lower() not in candidates.FREE_MAIL:
        return _res("possible_parent", f"Registry (NPI {npi}): its secure-messaging address is on {reg['ep_domain']}, shared by {reg['ep_n']} dental registrations (a group, or a shared software vendor); unreviewed",
                    f"Shared registry messaging domain ({reg['ep_domain']})", group_key=f"ep:{reg['ep_domain']}")
    owner_like = re.search(r"owner|dentist|dds|dmd|president|ceo|partner|member|principal|doctor|\bmd\b|secretary|treasurer", reg["ao_title"] or "", re.I)
    if reg["ao_n"] >= 10 or (reg["ao_n"] >= 3 and not owner_like):
        title = (reg["ao_title"] or "an official").title()
        return _res("possible_parent", f"Registry (NPI {npi}): the authorized official ({title}) is the same person for {reg['ao_n']} {HOME_NAME} dental practices, so these form a group (could be locally owned); unreviewed",
                    f"Shared registry official ({reg['ao_n']} practices)", group_key=f"ao:{reg.get('ao_key', '')}" if reg.get("ao_key") else "")
    return None


def peer_regions(region: Region):
    return [d for d in paths.STAGED.iterdir() if d.is_dir() and not d.name.startswith("_") and d.name != region.id]


def registrable(website: str) -> str:
    return closure._root(closure._host(website))


def domain_groups(df, web: dict, peers=None) -> dict[str, tuple[str, int]]:
    cfg = paths.cfg("web_platforms.yaml")
    skip, tlds, minloc = set(cfg["platforms"]), set(cfg["tlds"]), cfg["min_locations"]
    sites, per_row = {}, {}
    industry_of = dict(df.select("id", "industry").iter_rows())
    mine = set(industry_of)
    if peers is not None and peers.height:
        cols = ["id", "industry", "website", "address", "zip"]
        df = pl.concat([df.select(cols), peers.select(cols)]).unique(subset="id")
        industry_of = dict(df.select("id", "industry").iter_rows())
    for r in df.filter(pl.col("industry").is_in(list(SCRAPED)) & (pl.col("website") != "")).iter_rows(named=True):
        w = web.get(r["id"])
        doms = {registrable(r["website"])} | ({registrable(w["final_host"])} if w and w.get("final_host") else set())
        doms = {d for d in doms if d and d not in skip and d.rsplit(".", 1)[-1] not in tlds}
        per_row[r["id"]] = doms
        addr = re.sub(r"\W+", "", f"{r['address']}{r['zip']}".lower())
        for d in doms:
            sites.setdefault(d, set()).add(addr)
    return {i: best for i, doms in per_row.items() if i in mine
            and (best := max(((d, len(sites[d])) for d in doms), key=lambda x: x[1], default=None)) and best[1] >= minloc[industry_of[i]]}


def inherit_from_neighbors(df, res: list[dict]) -> int:
    flagged = {"pe", "possible_pe", "possible_parent", "corporate"}
    rows = df.select("id", "name", "phone", "address", "zip", "industry").to_dicts()
    def keys(r):
        ph = nppes.digits(r["phone"])
        return [f"a:{re.sub(r'\W+', '', (r['address'] + r['zip']).lower())}"] + ([f"p:{ph}"] if len(ph) == 10 else [])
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
            if (nb := next((j for j in index.get(k, []) if j != i and res[j]["status"] in flagged), None)) is not None:
                what = "phone number" if k.startswith("p:") else "street address"
                res[i] = {**_res("possible_parent", f"Same {what} as “{rows[nb]['name']}”, which is flagged ({res[nb]['status'].replace('_', ' ')}: {res[nb]['evidence'][:140]}); inherited, unreviewed",
                                 res[nb]["parent"], group_key=res[nb].get("group_key", "")), "review_lead": ""}
                n += 1
                break
    print(f"  inherited a lead from a neighbor: {n} places")
    return n


def find_candidates(df, texts: dict, firms, region: Region) -> dict[str, list[dict]]:
    if not texts:
        return {}
    vendor_rx = candidates.vendor_rx()
    names, sites = dict(df.select("id", "name").iter_rows()), dict(df.select("id", "website").iter_rows())
    per = {i: candidates.extract(t, names.get(i, ""), vendor_rx, sites.get(i, ""), HOME) for i, t in texts.items()}
    freq = candidates.frequency({i: [c for c in cs if not c["vendor"] and c["strength"] != "weak"] for i, cs in per.items()})
    for other in peer_regions(region):
        if (f := other / "web_candidates.parquet").exists():
            for slug_, n in pl.read_parquet(f).filter(~pl.col("vendor") & (pl.col("strength") != "weak")).group_by("slug").agg(pl.col("id").n_unique()).iter_rows():
                freq[slug_] += n
    rows, flagged = [], {}
    for i, cs in per.items():
        for c in cs:
            common = freq[(s := slug(c["name"]))] >= candidates.COMMON_AT
            rows.append({"id": i, "name": c["name"], "slug": s, "strength": c["strength"], "snippet": c["snippet"],
                         "vendor": c["vendor"], "common": common, "places": freq[s], "on_chain_list": any(rx.search(c["name"]) for rx, _ in firms)})
            if not c["vendor"] and not common and c["strength"] != "weak":
                flagged.setdefault(i, []).append({**c, "places": freq[s]})
    pl.DataFrame(rows, schema={"id": pl.String, "name": pl.String, "slug": pl.String, "strength": pl.String, "snippet": pl.String,
                               "vendor": pl.Boolean, "common": pl.Boolean, "places": pl.Int64, "on_chain_list": pl.Boolean}).write_parquet(region.staged / "web_candidates.parquet")
    for cs in flagged.values():
        cs.sort(key=lambda c: (c["strength"] != "strong", -c["places"]))
    print(f"  outside-owner candidates: {len(rows)} saved, {len(flagged)} practices flagged")
    return flagged


def run(region: Region) -> None:
    global HOME, HOME_NAME
    HOME, HOME_NAME = region.state, region.name
    path = region.staged / "facilities.parquet"
    # Restore previously excluded rows and drop prior classification columns for idempotent reruns.
    df = pl.read_parquet(path).drop([c for c in CLASSIFY_COLS], strict=False)
    if (ex_path := region.staged / "excluded.parquet").exists():
        back = pl.read_parquet(ex_path).drop("excluded_reason", strict=False)
        df = pl.concat([df, back.select([c for c in df.columns if c in back.columns])], how="diagonal").unique(subset="id", keep="first", maintain_order=True)
    web = {r["id"]: r for r in pl.read_parquet(p).iter_rows(named=True)} if (p := region.staged / "web_signals.parquet").exists() else {}
    texts = dict(pl.read_parquet(p).iter_rows()) if (p := region.staged / "web_texts.parquet").exists() else {}
    firms, weak, skip = _load()
    national = {(i, k): n for i, k, n in pl.read_parquet(paths.SHARED / "owner_national.parquet").iter_rows()}
    protect = re.compile("|".join(f"(?:{rx.pattern})" for rx, _ in firms), re.I)
    df, excluded = relevance.filter_places(df, texts, protect)
    excluded.write_parquet(region.staged / "excluded.parquet")
    print(f"  removed {excluded.height} non-clinic listings: " + ", ".join(f"{r} {n}" for r, n in excluded.group_by("excluded_reason").len().iter_rows()) if excluded.height else "  removed 0 non-clinic listings")
    rows = list(df.iter_rows(named=True))
    stale = closure.stale_duplicates([r for r in rows if r["industry"] in SCRAPED], texts)
    print(f"  old/duplicate listings (same phone + name, website shows one address): {len(stale)}")
    regs = {}
    if (nf := paths.SHARED / f"nppes_{region.id}_dental.parquet").exists():
        regs = nppes.match_places(df.filter(pl.col("industry") == "dentist"), pl.read_parquet(nf), region.id)
        print(f"  NPI registry matches: {len(regs)} dentist places")
    cands = find_candidates(df, texts, firms, region)
    peers = [pl.read_parquet(d / "facilities.parquet").select("id", "industry", "website", "address", "zip")
             for d in peer_regions(region) if (d / "facilities.parquet").exists()]
    shared = domain_groups(df.filter(~pl.col("id").is_in(list(stale))), web, pl.concat(peers) if peers else None)
    print(f"  shared-domain practices: {len(shared)}")
    res = [classify_row(r, web.get(r["id"]), firms, weak, skip, national, texts.get(r["id"], ""), cands.get(r["id"]), shared.get(r["id"]), regs.get(r["id"])) for r in rows]
    inherit_from_neighbors(df, res)
    dns = closure.dns_dead({closure._host(r["website"]) for r in rows if r["industry"] in SCRAPED and r["website"] and (web.get(r["id"]) or {}).get("scrape_status") == "failed"})
    lic = licenses.load() if region.state == "IL" else {}
    addr = licenses.address_index(region.id, lic) if lic else {}
    for r, out in zip(rows, res):
        w, tx, scraped = web.get(r["id"]), texts.get(r["id"], ""), r["industry"] in SCRAPED
        out["closure_note"] = (closure.note(r, w, tx, dns, r["id"] in regs) or licenses.lapsed_note(r, lic) or licenses.address_note({**r, "status": out["status"]}, addr) or stale.get(r["id"], "")) if scraped else ""
        out["site_note"] = closure.site_note(r, w, tx, dns, r["id"] in regs) if scraped else ""
    print(f"  possibly closed: {sum(1 for o in res if o['closure_note'])} places"
          f" ({sum(1 for o in res if o['closure_note'].startswith(('Listed under', 'The national provider')))} from a lapsed Illinois license); website notes: {sum(1 for o in res if o['site_note'])}")
    df = df.select([c for c in df.columns if c not in CLASSIFY_COLS]).hstack(pl.DataFrame(res, schema={c: pl.String for c in CLASSIFY_COLS}))
    df.write_parquet(path)
    print(df.group_by("industry", "status").len().sort("industry", "status"))
