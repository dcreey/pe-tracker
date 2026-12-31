import re
from collections import Counter

from . import paths
from .names import slug

NAME = r"((?:[A-Z][\w&'’.\-]*)(?:[ ,]+(?:&|and|of|the|[A-Z][\w&'’.\-]*)){0,7})"
LEGAL_SUFFIX = r"(?:LLC|L\.L\.C\.|Inc\.?|Incorporated|Corp\.?|Corporation|Company|Co\.|LP|L\.P\.|LLP|PLLC|P\.C\.|PC|Ltd\.?|Partners|Holdings|Group|Management|Alliance|Network)"
CUES = [
    ("strong", re.compile(r"\b(?:owned|operated|managed|administered)\s+(?:and\s+(?:operated|managed)\s+)?by\s+" + NAME)),
    ("strong", re.compile(r"\b(?:subsidiary|division|affiliate|brand)\s+of\s+(?:the\s+)?" + NAME)),
    ("strong", re.compile(r"\b(?:d/b/a|dba|doing business as)\b[^.]{0,60}?\b(?:of|for)\s+" + NAME)),
    ("strong", re.compile(r"\bpart of\s+(?:the\s+)?" + NAME + r"(?:\s+(?:family|network|group|team))?")),
    ("medium", re.compile(r"\bContact\s+" + NAME + r"\s+\d{1,6}\s")),
    ("medium", re.compile(r"\b(?:site|website)\s+(?:is\s+)?(?:provided|published|maintained)\s+by\s+" + NAME)),
    ("weak", re.compile(r"\b(" + r"[A-Z][\w&'’.\-]*(?:\s+[A-Z][\w&'’.\-]*){0,5},?\s+" + LEGAL_SUFFIX + r")(?!\w)")),
]
STATES = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
TRIM = re.compile(r"[\s,.;:\-]+$")
NOISE = re.compile(r"^(?:The|This|Our|Your|We|You|Us|It|Its|Any|All|Each|Such|These|Those|Section|Terms|Privacy|Policy|Notice|Website|Site|Services?|Practice|Dental|Dentistry|Veterinary|Animal|Hospital|Clinic|Please|If|In|For|By|Under|HIPAA|Illinois|IL|USA|U\.S\.)$", re.I)
GENERIC_WORDS = {"dental", "dentistry", "veterinary", "vet", "animal", "hospital", "clinic", "care", "center", "family",
                 "pet", "pets", "health", "healthcare", "associates", "group", "practice", "office", "of", "and", "the"}
BAD_WORDS = {"if", "you", "us", "our", "we", "info", "address", "read", "more", "treatment", "problems", "pain", "contact",
             "proud", "learn", "click", "here", "all", "rights", "reserved", "hours", "monday", "friday", "book", "now", "online",
             "directions", "appointment", "appointments", "services", "reviews", "patients", "new", "home", "menu", "search",
             "details", "location", "locations", "office", "today", "corporate", "section", "skip", "content", "feedback", "emergencies", "information", "accessibility", "touch", "get", "links", "testimonials", "previous",
             "member", "plan", "privacy", "policy", "notice", "visit", "chorus", "choir", "church"}
INDIVIDUAL = re.compile(r"^(?:Dr|Doctor|Mr|Mrs|Ms|Drs)\b\.?", re.I)
EMAIL_RX = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com", "comcast.net", "msn.com", "live.com",
             "me.com", "sbcglobal.net", "att.net", "ymail.com", "prodigy.net", "bellsouth.net", "mac.com", "protonmail.com", "verizon.net"}
COMMON_AT = 25


def vendor_rx():
    return re.compile("|".join(f"(?:{v})" for v in paths.cfg("web_vendors.yaml")["vendors"]), re.I)


def _tokens(s: str) -> set[str]:
    return {t for t in slug(s).split("-") if t and t not in GENERIC_WORDS and len(t) > 2}


def _clean_name(raw: str) -> str:
    name = TRIM.sub("", re.split(r"\.\s+(?=[A-Z])", raw)[0]).strip()
    if suffix := re.search(r"\b" + LEGAL_SUFFIX + r"(?![\w])", name):
        name = name[: suffix.end()]
    parts = name.split()
    while parts and NOISE.match(parts[0]):
        parts = parts[1:]
    return " ".join(parts)


def _near_practice(text: str, start: int, end: int, practice: str, window: int = 160) -> bool:
    words = [w for w in re.findall(r"[A-Za-z]+", practice) if len(w) > 2 and w.lower() not in GENERIC_WORDS]
    if len(words) < 2:
        return False
    ctx = text[max(0, start - window): end + window].lower()
    return all(w.lower() in ctx for w in words[:3])


def extract(text: str, practice: str, vendor_rx, website: str = "", home_state: str = "IL") -> list[dict]:
    own, seen, out = _tokens(practice), set(), []
    for base_strength, rx in CUES:
        for m in rx.finditer(text):
            strength, name = base_strength, _clean_name(m.group(1))
            toks, words = _tokens(name), {w.lower().strip(",.") for w in name.split()}
            if len(name) < 4 or len(name) > 70 or not toks or name.lower() in seen or INDIVIDUAL.match(name) or words & BAD_WORDS:
                continue
            if (name.isupper() and len(name) > 25) or (own and toks & own and len(toks & own) >= max(1, len(toks) // 2)):
                continue
            seen.add(name.lower())
            has_suffix = bool(re.search(LEGAL_SUFFIX + r"$", name))
            if rx.pattern.startswith(r"\bContact"):
                after = text[m.end(): m.end() + 140]
                if not (has_suffix or any(o.group(1) in STATES and o.group(1) != home_state for o in re.finditer(r"\b([A-Z]{2})\s+\d{5}\b", after))):
                    strength = "weak"
            if strength != "weak" and len([w for w in name.split() if w.lower() not in {"of", "and", "&", "the"}]) < 2 and not has_suffix:
                strength = "weak"
            if strength == "weak" and _near_practice(text, m.start(), m.end(), practice):
                strength = "medium"
            out.append({"name": name, "strength": strength, "cue": rx.pattern[:30],
                        "snippet": " ".join(text[max(0, m.start() - 70): m.end() + 70].split()), "vendor": bool(vendor_rx.search(name))})
    own_dom = ".".join(website.lower().removeprefix("https://").removeprefix("http://").removeprefix("www.").split("/")[0].split(".")[-2:])
    own_label, name_tokens = own_dom.split(".")[0], {t for t in _tokens(practice) if len(t) >= 4}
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


def frequency(per_place: dict[str, list[dict]]) -> Counter:
    return Counter(slug(c["name"]) for cands in per_place.values() for c in {slug(x["name"]): x for x in cands}.values())
