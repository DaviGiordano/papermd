"""Small text helpers used across extractors."""
from __future__ import annotations

import re

WS_RE = re.compile(r"\s+")
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>\])]+)", re.I)
ARXIV_IN_TEXT_RE = re.compile(
    r"(?:arxiv(?:\.org/(?:abs|pdf)/|:\s*| preprint arxiv:\s*))((?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)",
    re.I,
)
URL_RE = re.compile(r"https?://[^\s<>\])]+", re.I)
LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "ft", "ﬆ": "st"})


def squash(text: str) -> str:
    """Collapse all whitespace runs and trim."""
    return WS_RE.sub(" ", text).strip()


def identifiers(text: str) -> dict:
    """Pull DOI / arXiv id / first URL out of a reference string."""
    out = {"doi": "", "arxiv_id": "", "url": ""}
    if m := DOI_RE.search(text):
        out["doi"] = m.group(1).rstrip(".,;")
    if m := ARXIV_IN_TEXT_RE.search(text):
        out["arxiv_id"] = m.group(1)
    if m := URL_RE.search(text):
        out["url"] = m.group(0).rstrip(".,;")
    return out


def slugify(text: str, fallback: str = "paper", limit: int = 80) -> str:
    slug = re.sub(r"[^A-Za-z0-9.\-]+", "-", text).strip("-.")
    return (slug[:limit].rstrip("-.") or fallback)


ORG_WORDS = re.compile(
    r"universit|institut|department|laborator|\blabs?\b|school|college|research|academy|center|centre|"
    r"faculty|corporation|\binc\b|\bltd\b|google|microsoft|deepmind|openai|\bmeta\b|\bibm\b|\bnvidia\b|"
    r"\bgroup\b|technolog|\bdept\b|hospital|\bcompany\b|foundation|abstract",
    re.I,
)
NAME_PARTICLES = {"de", "van", "von", "der", "den", "la", "le", "di", "da", "del", "bin", "al", "dos", "el", "ten"}
NAME_SPLIT_RE = re.compile(r",|;|&|\band\b|\\AND|\\And|\^\S*")


def split_names(text: str) -> list[str]:
    """Person names found in one line of an author block (precision over recall)."""
    names = []
    for piece in NAME_SPLIT_RE.split(text):
        name = squash(re.sub(r"[\d*†‡§¶∗⋆♠♣♢♡#]+", " ", piece)).strip(" .,")
        tokens = name.split()
        if not 2 <= len(tokens) <= 5 or "@" in name or ORG_WORDS.search(name):
            continue
        if not all(t[0].isupper() or t.lower() in NAME_PARTICLES for t in tokens):
            continue
        if any(len(t) > 1 and t.isupper() and not t.endswith(".") for t in tokens) and len(tokens) == 2 and all(t.isupper() for t in tokens):
            continue  # "NEW YORK", "UC BERKELEY"
        names.append(name)
    return names
