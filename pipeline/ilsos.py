import time

from . import paths

PAGE = "https://www.ilsos.gov/data/bus-serv-home.html"
FILES = {
    "llc": {"Master": "llcallmst.zip", "Managers": "llcallmgr.zip", "Agent": "llcallagt.zip", "Company Name": "llcallnam.zip",
            "Assumed": "llcallase.zip", "Old Names": "llcallold.zip", "Annual Report": "llcallarp.zip", "Series": "llcallser.zip"},
    "corp": {"Master": "cdxallmst.zip", "Agent": "cdxallagt.zip", "Annual Report": "cdxallarp.zip", "Company Name": "cdxallnam.zip",
             "Assumed/Old Names": "cdxallaon.zip", "Stock": "cdxallstk.zip", "Other": "cdxalloth.zip"},
}
PRIORITY = [("llc", "Master"), ("llc", "Managers"), ("llc", "Agent"), ("corp", "Master"), ("corp", "Agent"), ("corp", "Annual Report")]


def download(everything: bool = False, max_age_days: int = 25, force: bool = False) -> list[str]:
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
        page = browser.new_context(accept_downloads=True).new_page()
        try:
            page.goto(PAGE, wait_until="networkidle", timeout=60000)
        except Exception as e:
            browser.close()
            print(f"  ilsos: the Secretary of State's site refused automated access ({type(e).__name__}: {str(e)[:120]}).\n"
                  f"  Not working around it. Download the files yourself from {PAGE} into {out}/ "
                  "(see docs/ilsos.md), then rerun; the pipeline reads whatever is there.", flush=True)
            return got
        for section, label in todo:
            card = page.locator("div", has=page.get_by_text("LLC Bulk Data" if section == "llc" else "Corporations Bulk Data", exact=True)).last
            try:
                with page.expect_download(timeout=600000) as dl:
                    card.get_by_role("link", name=label, exact=True).first.click()
                target = out / FILES[section][label]
                dl.value.save_as(target)
                got.append(FILES[section][label])
                print(f"  ilsos: {target.name} {target.stat().st_size / 1e6:.1f} MB", flush=True)
            except Exception as e:  # stop on block/layout change; never evade
                print(f"  ilsos: could not download {section} {label}: {type(e).__name__}: {str(e)[:200]}", flush=True)
                break
            time.sleep(3)
        browser.close()
    return got
