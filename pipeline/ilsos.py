"""Illinois Secretary of State bulk business data (Business Data Transparency Act, P.A. 102-0049).

Free public files: LLC (master, managers, agents, ...) and corporation (master, agents, annual
reports with officers, ...). The host (apps.ilsos.gov) refuses plain HTTP clients (HTTP 403 from
its bot protection) but serves a normal browser session, so the files are fetched the way a person
would: open the data page in headless Chromium and click each download link, one at a time.
No stealth or fingerprint tricks. If the site starts refusing this too, the step stops and says so.

Status (Oct 2026): both plain HTTP clients and headless Chromium are refused by the host's bot protection
(HTTP 403 / ERR_HTTP2_PROTOCOL_ERROR), so the files are currently downloaded by hand into data/raw/ilsos/
about monthly; everything downstream is automatic. If the site ever accepts this step, nothing else changes.

The state's terms forbid automated queries to its *search* website; these bulk files are the
sanctioned machine-readable route. Files are refreshed daily by the state, so run this at most
monthly (see `max_age_days`).
"""

import time

from . import paths

PAGE = "https://www.ilsos.gov/data/bus-serv-home.html"
# link text -> saved file name; (set, label) pairs as they appear on the page
FILES = {
    "llc": {"Master": "llcallmst.zip", "Managers": "llcallmgr.zip", "Agent": "llcallagt.zip", "Company Name": "llcallnam.zip",
            "Assumed": "llcallase.zip", "Old Names": "llcallold.zip", "Annual Report": "llcallarp.zip", "Series": "llcallser.zip"},
    "corp": {"Master": "cdxallmst.zip", "Agent": "cdxallagt.zip", "Annual Report": "cdxallarp.zip", "Company Name": "cdxallnam.zip",
             "Assumed/Old Names": "cdxallaon.zip", "Stock": "cdxallstk.zip", "Other": "cdxalloth.zip"},
}
PRIORITY = [("llc", "Master"), ("llc", "Managers"), ("llc", "Agent"), ("corp", "Master"), ("corp", "Agent"), ("corp", "Annual Report")]


def download(everything: bool = False, max_age_days: int = 25, force: bool = False) -> list[str]:
    """Download the files (the priority six by default) with headless Chromium. Returns what was fetched."""
    from playwright.sync_api import sync_playwright

    out = paths.ensure(paths.RAW / "ilsos")
    wanted = [(s, l) for s, labels in FILES.items() for l in labels] if everything else PRIORITY
    todo = [(s, l) for s, l in wanted
            if force or not (out / FILES[s][l]).exists() or time.time() - (out / FILES[s][l]).stat().st_mtime > max_age_days * 86400]
    if not todo:
        print("  ilsos: files are fresh", flush=True)
        return []
    got = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(accept_downloads=True)
        page = ctx.new_page()
        try:
            page.goto(PAGE, wait_until="networkidle", timeout=60000)
        except Exception as e:
            browser.close()
            print(f"  ilsos: the Secretary of State's site refused automated access ({type(e).__name__}: {str(e)[:120]}).\n"
                  f"  Not working around it. Download the files yourself from {PAGE} into {out}/ "
                  "(see docs/ilsos.md), then rerun; the pipeline reads whatever is there.", flush=True)
            return got
        for section, label in todo:
            # each section is a card headed "Corporations Bulk Data" / "LLC Bulk Data"
            card = page.locator("div", has=page.get_by_text("LLC Bulk Data" if section == "llc" else "Corporations Bulk Data", exact=True)).last
            link = card.get_by_role("link", name=label, exact=True).first
            try:
                with page.expect_download(timeout=600000) as dl:
                    link.click()
                target = out / FILES[section][label]
                dl.value.save_as(target)
                got.append(FILES[section][label])
                print(f"  ilsos: {target.name} {target.stat().st_size / 1e6:.1f} MB", flush=True)
            except Exception as e:  # blocked or changed page: stop, never work around it
                print(f"  ilsos: could not download {section} {label}: {type(e).__name__}: {str(e)[:200]}", flush=True)
                break
            time.sleep(3)  # one at a time, politely
        browser.close()
    return got
