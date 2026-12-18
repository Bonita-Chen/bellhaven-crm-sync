"""Normalization helpers for addresses, names, phones.

Matching is address-first: two records describe the same building when the
house number + normalized street agree within the same state (and city or zip).
Names are only supporting evidence, because the data contains same-name
facilities in different cities and renamed facilities at the same address.
"""
import re
from difflib import SequenceMatcher

STREET_WORDS = {
    "street": "st", "str": "st",
    "avenue": "ave", "av": "ave",
    "road": "rd",
    "drive": "dr",
    "boulevard": "blvd",
    "lane": "ln",
    "court": "ct",
    "place": "pl",
    "parkway": "pkwy",
    "highway": "hwy",
    "pk": "pike", "pke": "pike",
    "circle": "cir",
    "terrace": "ter",
    "square": "sq",
    "trail": "trl",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw",
}

NAME_WORDS = {
    "rehab": "rehabilitation",
    "centre": "center",
    "ctr": "center",
    "&": "and",
}
NAME_STOPWORDS = {"of", "the", "at", "and", "a", "-"}
BRAND_WORDS = {"bellhaven"}

PO_BOX_RE = re.compile(r"^\s*p\.?\s*o\.?\s*box\b", re.I)


def clean(s: str) -> str:
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def is_po_box(street: str) -> bool:
    return bool(PO_BOX_RE.match(street or ""))


def street_parts(street: str):
    """Return (house_number, normalized_street_name) or (None, None) for PO boxes/blank."""
    if not street or is_po_box(street):
        return None, None
    tokens = clean(street).split()
    if not tokens or not re.match(r"^\d+[a-z]?$", tokens[0]):
        return None, " ".join(STREET_WORDS.get(t, t) for t in tokens) or None
    number = tokens[0]
    rest = " ".join(STREET_WORDS.get(t, t) for t in tokens[1:])
    return number, rest


def zip5(z: str) -> str:
    digits = re.sub(r"\D", "", z or "")
    return digits[:5]


def phone10(p: str) -> str:
    digits = re.sub(r"\D", "", p or "")
    return digits[-10:] if len(digits) >= 10 else ""


def name_tokens(name: str, drop_brand: bool = True):
    s = (name or "").lower().replace("health care", "healthcare")
    s = s.replace("&", " & ")
    raw = re.sub(r"[^a-z0-9& ]+", " ", s).split()
    out = []
    for t in raw:
        t = NAME_WORDS.get(t, t)
        if t in NAME_STOPWORDS:
            continue
        if drop_brand and t in BRAND_WORDS:
            continue
        out.append(t)
    return out


def name_similarity(a: str, b: str) -> float:
    """0..1, brand word removed, max of token Jaccard and sequence ratio."""
    ta, tb = name_tokens(a), name_tokens(b)
    if not ta or not tb:
        return 0.0
    jac = len(set(ta) & set(tb)) / len(set(ta) | set(tb))
    seq = SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()
    return round(max(jac, seq), 2)


def names_equivalent(a: str, b: str) -> bool:
    """True when two names differ only by formatting/abbreviation (keeps brand word)."""
    return name_tokens(a, drop_brand=False) == name_tokens(b, drop_brand=False)


def map_care_types(offerings, care_map):
    mapped = []
    for o in offerings or []:
        v = care_map.get(o.strip().lower())
        if v and v not in mapped:
            mapped.append(v)
    return mapped
