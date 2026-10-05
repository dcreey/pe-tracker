"""Candidate outside owners named on a practice's legal / about pages.

The curated chain list (config/pe_firms.yaml) only knows what we have seen. This finds names
we have NOT seen: an entity the page says owns, operates or manages the practice, is its
parent, or is the legal contact. Candidates are *leads*: they are kept with the quote they came
from, flagged on the map as "possible outside owner", and cleaned up later (validation,
de-duplication, vendor filtering). Nothing is discarded for being unfamiliar.
"""

import re
from collections import Counter

import yaml

from . import paths
from .names import slug

NAME = r"((?:[A-Z][\w&'’.\-]*)(?:[ ,]+(?:&|and|of|the|[A-Z][\w&'’.\-]*)){0,7})"
LEGAL_SUFFIX = r"(?:LLC|L\.L\.C\.|Inc\.?|Incorporated|Corp\.?|Corporation|Company|Co\.|LP|L\.P\.|LLP|PLLC|P\.C\.|PC|Ltd\.?|Partners|Holdings|Group|Management|Alliance|Network)"
# cue (strength): the wording that says someone else is involved in running the practice
CUES = [
    ("strong", re.compile(r"\b(?:owned|operated|managed|administered)\s+(?:and\s+(?:operated|managed)\s+)?by\s+" + NAME)),
    ("strong", re.compile(r"\b(?:subsidiary|division|affiliate|brand)\s+of\s+(?:the\s+)?" + NAME)),
    ("strong", re.compile(r"\b(?:d/b/a|dba|doing business as)\b[^.]{0,60}?\b(?:of|for)\s+" + NAME)),
    ("strong", re.compile(r"\bpart of\s+(?:the\s+)?" + NAME + r"(?:\s+(?:family|network|group|team))?")),
    ("medium", re.compile(r"\bContact\s+" + NAME + r"\s+\d{1,6}\s")),
    ("medium", re.compile(r"\b(?:site|website)\s+(?:is\s+)?(?:provided|published|maintained)\s+by\s+" + NAME)),
    # Any legal-entity name: kept for later cleanup but never flagged on its own (most are the practice's own LLC).
    ("weak", re.compile(r"\b(" + r"[A-Z][\w&'’.\-]*(?:\s+[A-Z][\w&'’.\-]*){0,5},?\s+" + LEGAL_SUFFIX + r")(?!\w)")),
]
STATES = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
TRIM = re.compile(r"[\s,.;:\-]+$")
NOISE = re.compile(r"^(?:The|This|Our|Your|We|You|Us|It|Its|Any|All|Each|Such|These|Those|Section|Terms|Privacy|Policy|Notice|Website|Site|Services?|Practice|Dental|Dentistry|Veterinary|Animal|Hospital|Clinic|Please|If|In|For|By|Under|HIPAA|Illinois|IL|USA|U\.S\.)$", re.I)
GENERIC_WORDS = {"dental", "dentistry", "veterinary", "vet", "animal", "hospital", "clinic", "care", "center", "family",
                 "pet", "pets", "health", "healthcare", "associates", "group", "practice", "office", "of", "and", "the"}


def vendor_rx():
    cfg = yaml.safe_load((paths.CONFIG / "web_vendors.yaml").read_text())["vendors"]
    return re.compile("|".join(f"(?:{v})" for v in cfg), re.I)


def _tokens(s: str) -> set[str]:
    return {t for t in slug(s).split("-") if t and t not in GENERIC_WORDS and len(t) > 2}


BAD_WORDS = {"if", "you", "us", "our", "we", "info", "address", "read", "more", "treatment", "problems", "pain", "contact",
             "proud", "learn", "click", "here", "all", "rights", "reserved", "hours", "monday", "friday", "book", "now", "online",
             "directions", "appointment", "appointments", "services", "reviews", "patients", "new", "home", "menu", "search",
             "details", "location", "locations", "office", "today", "corporate", "section", "skip", "content", "menu",
             "feedback", "emergencies", "information", "accessibility", "touch", "get", "links", "testimonials", "previous",
             "member", "plan", "privacy", "policy", "notice", "visit", "chorus", "choir", "church"}
INDIVIDUAL = re.compile(r"^(?:Dr|Doctor|Mr|Mrs|Ms|Drs)\b\.?", re.I)  # "owned by Dr Smith": an individual owner


def _clean_name(raw: str) -> str:
    name = re.split(r"\.\s+(?=[A-Z])", raw)[0]  # stop at the end of the sentence ("..., Inc. All rights reserved")
    name = TRIM.sub("", name).strip()
    suffix = re.search(r"\b" + LEGAL_SUFFIX + r"(?![\w])", name)
    if suffix:  # "Acme Dental Partners, LLC Personal Data ..." -> "Acme Dental Partners, LLC"
        name = name[: suffix.end()]
    parts = name.split()
    while parts and NOISE.match(parts[0]):
        parts = parts[1:]
    return " ".join(parts)


EMAIL_RX = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com", "comcast.net", "msn.com", "live.com", "me.com", "sbcglobal.net", "att.net"}


def _near_practice(text: str, start: int, end: int, practice: str, window: int = 160) -> bool:
    """Is the practice's own name within a short distance of this match? "<Practice> and <Entity>" is how
    privacy policies name the legal entity that actually operates a practice."""
    words = [w for w in re.findall(r"[A-Za-z]+", practice) if len(w) > 2 and w.lower() not in GENERIC_WORDS]
    if len(words) < 2:
        return False
    ctx = text[max(0, start - window): end + window].lower()
    return all(w.lower() in ctx for w in words[:3])


def extract(text: str, practice: str, vendor_rx, website: str = "", home_state: str = "IL") -> list[dict]:
    """Candidates from one practice's legal/about text: [{name, cue, strength, snippet, vendor}]."""
    own = _tokens(practice)
    seen, out = set(), []
    for strength, rx in CUES:
        for m in rx.finditer(text):
            name = _clean_name(m.group(1))
            toks = _tokens(name)
            words = {w.lower().strip(",.") for w in name.split()}
            if len(name) < 4 or len(name) > 70 or not toks or name.lower() in seen or INDIVIDUAL.match(name) or words & BAD_WORDS:
                continue
            if name.isupper() and len(name) > 25:  # a shouted heading, not a company
                continue
            if own and toks & own and len(toks & own) >= max(1, len(toks) // 2):
                continue  # that's the practice's own name
            seen.add(name.lower())
            # One-word names ("Chicago", "Details") are almost always noise unless they carry a company suffix.
            if rx.pattern.startswith(r"\bContact"):  # "Contact X <address>": real if X is a company or the address is out of state
                after = text[m.end(): m.end() + 140]
                out_of_state = any(o.group(1) in STATES and o.group(1) != home_state for o in re.finditer(r"\b([A-Z]{2})\s+\d{5}\b", after))
                if not (out_of_state or re.search(LEGAL_SUFFIX + r"$", name)):
                    strength = "weak"
            if strength != "weak" and len([w for w in name.split() if w.lower() not in {"of", "and", "&", "the"}]) < 2 and not re.search(LEGAL_SUFFIX + r"$", name):
                strength = "weak"
            if strength == "weak" and _near_practice(text, m.start(), m.end(), practice):
                strength = "medium"
            out.append({"name": name, "strength": strength, "cue": rx.pattern[:30],
                        "snippet": " ".join(text[max(0, m.start() - 70): m.end() + 70].split()),
                        "vendor": bool(vendor_rx.search(name))})
    # A privacy/terms contact email at someone else's domain: the policy is written by (and for) another company.
    # The practice's own domain doesn't count, however it is spelled: the same name with another ending
    # (richmananimalclinic.com site, info@richmananimalclinic.net email) or any domain containing the practice's own name.
    own_dom = ".".join(website.removeprefix("https://").removeprefix("http://").removeprefix("www.").split("/")[0].split(".")[-2:])
    own_label = own_dom.split(".")[0]
    name_tokens = {t for t in _tokens(practice) if len(t) >= 4}
    for m in EMAIL_RX.finditer(text):
        dom = ".".join(m.group(1).lower().split(".")[-2:])
        label = dom.split(".")[0]
        if dom in FREE_MAIL or dom == own_dom or dom in seen or vendor_rx.search(dom):
            continue
        if (own_label and label == own_label) or any(t in re.sub(r"[^a-z0-9]", "", label) for t in name_tokens):
            continue
        seen.add(dom)
        out.append({"name": dom, "strength": "medium", "cue": "contact email at another domain",
                    "snippet": " ".join(text[max(0, m.start() - 110): m.end() + 80].split()), "vendor": False})
    return out


# A candidate that appears on this many unrelated practices is almost certainly a vendor or a product
# brand, not an owner. It is still saved (marked `common`) so it can be reviewed, just not flagged.
COMMON_AT = 25


def frequency(per_place: dict[str, list[dict]]) -> Counter:
    return Counter(slug(c["name"]) for cands in per_place.values() for c in {slug(x["name"]): x for x in cands}.values())
