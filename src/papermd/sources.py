"""Work out what the user handed us: an arXiv paper, a local file, or some other URL."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import unquote, urlparse

NEW_ID = r"\d{4}\.\d{4,5}"
OLD_ID = r"[a-z][a-z\-]+(?:\.[A-Za-z]{2})?/\d{7}"
ID_RE = re.compile(rf"(?P<id>{NEW_ID}|{OLD_ID})(?P<v>v\d+)?", re.I)
BARE_RE = re.compile(rf"(?:arxiv:)?\s*(?P<id>{NEW_ID}|{OLD_ID})(?P<v>v\d+)?(?:\.pdf)?", re.I)

ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org", "browse.arxiv.org", "xxx.lanl.gov"}
AR5IV_HOSTS = {"ar5iv.labs.arxiv.org", "ar5iv.org", "www.ar5iv.org", "ar5iv.arxiv.org"}
MIRROR_HOSTS = {"alphaxiv.org", "www.alphaxiv.org", "huggingface.co", "hf.co", "arxiv.gg"}
DOI_HOSTS = {"doi.org", "dx.doi.org"}
KNOWN_HOSTS = ARXIV_HOSTS | AR5IV_HOSTS | MIRROR_HOSTS | DOI_HOSTS


class SourceError(ValueError):
    pass


@dataclass(frozen=True)
class ArxivRef:
    id: str  # "2401.12345" or "hep-th/9901001"
    version: str = ""  # "v2" or ""
    rendition: str = field(default="", compare=False)  # "ar5iv" when the user gave an ar5iv URL

    @property
    def full(self) -> str:
        return f"{self.id}{self.version}"


@dataclass(frozen=True)
class LocalFile:
    path: Path
    kind: str  # "pdf" | "html"


@dataclass(frozen=True)
class RemoteUrl:
    url: str


def _ref(match: re.Match) -> ArxivRef:
    return ArxivRef(match.group("id"), (match.group("v") or "").lower())


def parse_arxiv_id(text: str) -> ArxivRef | None:
    """Return an ArxivRef if `text` is a bare arXiv identifier, else None."""
    match = BARE_RE.fullmatch(text.strip())
    return _ref(match) if match else None


def sniff_file(path: Path) -> str:
    with path.open("rb") as handle:
        head = handle.read(2048)
    if b"%PDF-" in head[:1024]:
        return "pdf"
    lowered = head.lower()
    if b"<html" in lowered or b"<!doctype html" in lowered or path.suffix.lower() in {".html", ".htm", ".xhtml"}:
        return "html"
    if path.suffix.lower() == ".pdf":
        return "pdf"
    raise SourceError(f"{path}: not a PDF or HTML file")


def resolve(source: str) -> ArxivRef | LocalFile | RemoteUrl:
    source = source.strip()
    if not source:
        raise SourceError("empty source")

    # 1. Something that exists on disk always wins.
    if not re.match(r"^[a-z][a-z0-9+.\-]*://", source, re.I):
        path = Path(source).expanduser()
        if path.is_file():
            return LocalFile(path.resolve(), sniff_file(path))
        ref = parse_arxiv_id(source)
        if ref:
            return ref
        if path.is_dir():
            raise SourceError(f"{source}: is a directory, expected a PDF file")
        if source.split("/", 1)[0].lower() in KNOWN_HOSTS and "/" in source:
            return resolve("https://" + source)  # "arxiv.org/abs/..." typed without the scheme
        hint = " (file not found)" if path.suffix or "/" in source or "\\" in source else ""
        raise SourceError(f"{source}: not an arXiv id, URL or existing file{hint}")

    # 2. URLs.
    url = urlparse(source)
    if url.scheme == "file":
        path = Path(unquote(url.path))
        if not path.is_file():
            raise SourceError(f"{source}: file not found")
        return LocalFile(path, sniff_file(path))
    if url.scheme not in {"http", "https"}:
        raise SourceError(f"{source}: unsupported URL scheme")
    host = (url.hostname or "").lower()
    path_text = unquote(url.path)
    if host in ARXIV_HOSTS or host in AR5IV_HOSTS or host in MIRROR_HOSTS:
        match = ID_RE.search(path_text)
        if match:
            ref = _ref(match)
            return replace(ref, rendition="ar5iv") if host in AR5IV_HOSTS else ref
    if host in DOI_HOSTS:
        match = re.search(rf"10\.48550/arxiv\.(?P<id>{NEW_ID}|{OLD_ID})(?P<v>v\d+)?", path_text, re.I)
        if match:
            return _ref(match)
    return RemoteUrl(source)
