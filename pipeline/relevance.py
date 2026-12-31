import re

import polars as pl

from . import paths

SCRAPED = {"dentist", "veterinarian"}


def _rx(v) -> re.Pattern:
    return re.compile("|".join(f"(?:{x})" for x in v) if isinstance(v, list) else v, re.I)


def load():
    c = paths.cfg("relevance.yaml")
    return {"name_bad": _rx(c["name_not_a_clinic"]), "name_ok": _rx(c["name_clinic_words"]), "breeder": _rx(c["text_breeder"]),
            "clinic": _rx(c["text_clinic"]), "b2b": _rx(c["text_b2b"]), "patient": _rx(c["text_patient"]),
            "alt": _rx(c["alternates_not_a_clinic"]), "min_breeder": c["min_breeder_hits"], "min_b2b": c["min_b2b_hits"],
            "max_clinic": c["max_clinic_hits_to_still_remove"], "site_bad": _rx(c["website_not_a_clinic"]), "max_text": c["max_clinic_hits_text_rules"]}


def reason(row: dict, text: str, rules: dict) -> str:
    name = row["name"] or ""
    name_ok = bool(rules["name_ok"].search(name))
    clinic_hits = len(rules["clinic"].findall(text)) if text else 0
    if rules["name_bad"].search(name) and not name_ok:
        return "" if clinic_hits >= 4 else "name says it is not a clinic"
    if (row.get("alternates") or "") and rules["alt"].search(row["alternates"]) and not name_ok and clinic_hits < 4:
        return "Overture secondary category is not a clinic"
    host = re.sub(r"^https?://(www\.)?", "", (row.get("website") or "").lower()).split("/")[0]
    if host and rules["site_bad"].search(host) and not name_ok and clinic_hits < rules["max_text"] * 2:
        return "website address looks like a supplier or lab"
    if text and not name_ok:
        if len(rules["breeder"].findall(text)) >= rules["min_breeder"] and clinic_hits <= rules["max_clinic"]:
            return "website sells or adopts out animals"
        if len(rules["b2b"].findall(text)) >= rules["min_b2b"] and len(rules["patient"].findall(text)) <= 1 and clinic_hits < rules["max_text"]:
            return "website serves businesses, not patients"
    return ""


def filter_places(df: pl.DataFrame, texts: dict[str, str], protect: re.Pattern | None = None) -> tuple[pl.DataFrame, pl.DataFrame]:
    rules, keep, drop = load(), [], []
    for r in df.iter_rows(named=True):
        text = texts.get(r["id"], "")
        protected = bool(protect and (protect.search(r["name"] or "") or protect.search(text)))
        why = "" if protected or r["industry"] not in SCRAPED else reason(r, text, rules)
        (drop if why else keep).append({**r, "excluded_reason": why} if why else r)
    kept = pl.DataFrame(keep, schema=df.schema) if keep else df.head(0)
    excl = pl.DataFrame(drop, schema={**df.schema, "excluded_reason": pl.String}) if drop else df.head(0).with_columns(pl.lit("").alias("excluded_reason"))
    return kept, excl
