import re

SUFFIX = re.compile(r"\b(inc|llc|l l c|lp|l p|llp|ltd|corp|corporation|co|company|the|holdings?)\b")


def slug(name: str) -> str:
    s = SUFFIX.sub(" ", re.sub(r"[^a-z0-9 ]", " ", name.lower()))
    return "-".join(s.split())


def pretty(name: str) -> str:
    if name != name.upper():
        return name
    return re.sub(r"\b(Llc|Lp|Llp|Lllp|Inc|Ii|Iii|Iv|Snf|Opco|Propco|Hc|Usa|Us)\b", lambda m: m.group(1).upper(), name.title())
