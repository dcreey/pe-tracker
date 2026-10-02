"""Owner-name normalization shared by the pipeline steps."""

import re

SUFFIX = re.compile(r"\b(inc|llc|l l c|lp|l p|llp|ltd|corp|corporation|co|company|the|holdings?)\b")


def slug(name: str) -> str:
    """Stable id for an owner so "US Renal Care, Inc." and "US Renal Care" are one entity."""
    s = re.sub(r"[^a-z0-9 ]", " ", name.lower())
    s = SUFFIX.sub(" ", s)
    return "-".join(s.split())


def pretty(name: str) -> str:
    """CMS gives ALL CAPS; title-case it but keep legal suffixes upper."""
    if name != name.upper():
        return name
    t = name.title()
    return re.sub(r"\b(Llc|Lp|Llp|Lllp|Inc|Ii|Iii|Iv|Snf|Opco|Propco|Hc|Usa|Us)\b", lambda m: m.group(1).upper(), t)
