"""Save a paper's images next to the output, when the user asks for them.

By default no image is fetched and none is linked: the caption or the description stands in.
With a folder to put them in, the images are downloaded and the Markdown points at the copies.
Everything here assumes the page is hostile and that nobody is watching the run:

- only images served from where the page itself came from are requested, without following
  redirects, so a page cannot make the tool call another host;
- a file is kept only if its first bytes say PNG, JPEG, GIF or WebP and its header gives a
  sane size. That leaves out SVG, which can carry scripts, and anything that is not an image.
  The content is never decoded here;
- file names are made up here (`<paper>-001.png`), never taken from the page, and files are
  written through a temporary file in the chosen folder, which replaces rather than follows
  whatever is at that name;
- the number of images, the size of each and the total are capped.
"""
from __future__ import annotations

import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse
from urllib.request import url2pathname

from .fetch import DAY, FetchError, Fetcher
from .model import Document
from .safety import IMAGE_RE, map_text, md_target, same_origin
from .textutil import slugify

MAX_IMAGES = 300  # per paper
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 250 * 1024 * 1024  # per paper
MAX_PIXELS = 50_000_000  # a few kilobytes of PNG can claim a picture that needs gigabytes to open
MAX_SIDE = 30_000


class _Skip(Exception):
    """This image is not saved; the message says why."""


def image_urls(doc: Document) -> list[str]:
    """URLs of the images the document refers to, in reading order, each once."""
    found: dict[str, None] = {}

    def collect(piece: str) -> str:
        found.update((match.group(2), None) for match in IMAGE_RE.finditer(piece) if match.group(2))
        return piece

    texts = [doc.abstract, *(block.text for block in doc.blocks())]
    texts += [note.text for note in doc.footnotes] + [reference.text for reference in doc.references]
    for text in texts:
        if "![" in text:
            map_text(text, collect)  # not what merely looks like an image inside code or math
    return list(found)


def _be(data: bytes, at: int, size: int) -> int:
    return int.from_bytes(data[at : at + size], "big")


def _le(data: bytes, at: int, size: int) -> int:
    return int.from_bytes(data[at : at + size], "little")


def sniff(data: bytes) -> tuple[str, int, int] | None:
    """(extension, width, height) if `data` starts like a PNG, JPEG, GIF or WebP file, else None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return "png", _be(data, 16, 4), _be(data, 20, 4)
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif", _le(data, 6, 2), _le(data, 8, 2)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X":
            return "webp", _le(data, 24, 3) + 1, _le(data, 27, 3) + 1
        if chunk == b"VP8L" and data[20:21] == b"\x2f":
            bits = _le(data, 21, 4)
            return "webp", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            return "webp", _le(data, 26, 2) & 0x3FFF, _le(data, 28, 2) & 0x3FFF
        return None
    if data[:3] == b"\xff\xd8\xff":
        at = 2
        for _ in range(4000):  # segments before the frame header: a real file has a handful
            if at + 9 > len(data) or data[at] != 0xFF:
                break
            marker = data[at + 1]
            if marker == 0xFF:  # padding
                at += 1
            elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # no payload
                at += 2
            elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # start of frame
                return "jpg", _be(data, at + 7, 2), _be(data, at + 5, 2)
            else:
                at += 2 + _be(data, at + 2, 2)
    return None


def _read(url: str, page: str, fetcher: Fetcher) -> bytes:
    if not same_origin(url, page):
        raise _Skip("not served from where the paper is")
    if urlparse(url).scheme.lower() == "file":
        return _read_local(url, page)
    try:
        response = fetcher.get(url, max_age=30 * DAY, max_bytes=MAX_IMAGE_BYTES, follow_redirects=False)
    except FetchError as exc:
        raise _Skip("too large" if "larger than" in str(exc) else "could not be fetched") from exc
    if response.status != 200:
        raise _Skip("redirected elsewhere" if 300 <= response.status < 400 else f"HTTP {response.status}")
    if not same_origin(response.final_url, page):  # an answer cached by a request that did follow redirects
        raise _Skip("redirected elsewhere")
    try:
        if response.path.stat().st_size > MAX_IMAGE_BYTES:
            raise _Skip("too large")
        return response.content
    except OSError as exc:
        raise _Skip("could not be read") from exc


def _read_local(url: str, page: str) -> bytes:
    """An image that belongs to a page saved on disk: a regular file inside the page's folder,
    where it really is (a link that leads out of the folder is not followed)."""
    try:
        folder = Path(url2pathname(urlparse(page).path)).parent.resolve(strict=True)
        path = Path(url2pathname(urlparse(url).path)).resolve(strict=True)
        if folder not in path.parents or not path.is_file():
            raise _Skip("outside the page's folder")
        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise _Skip("too large")
        return path.read_bytes()
    except (OSError, ValueError) as exc:
        raise _Skip("not found") from exc


def _write(target: Path, data: bytes) -> None:
    """Write through an exclusive temporary file and rename it into place: a link or file that
    someone put at `target` is replaced, never written through."""
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".papermd-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(name, 0o644)  # data, readable like any other output file; never executable
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _link(path: Path, relative_to: Path) -> str:
    """How the Markdown refers to a saved file: a relative path with forward slashes."""
    try:
        link = Path(os.path.relpath(path.resolve(), relative_to.resolve())).as_posix()
    except ValueError:  # another drive on Windows: no relative path exists
        return md_target(path.resolve().as_uri())
    if ":" in link.split("/", 1)[0]:
        link = "./" + link  # "a:b/c.png" would read as a URL with the scheme "a"
    return md_target(link)


def save_images(
    doc: Document,
    folder: str | os.PathLike,
    fetcher: Fetcher,
    *,
    stem: str = "paper",
    relative_to: str | os.PathLike | None = None,
    log: Callable[[str], None] = lambda _: None,
) -> dict[str, str]:
    """Download the images of `doc` into `folder` and return {image URL: link to the saved file}.

    Pass the result as `RenderOptions(images=...)`. Links are relative to `relative_to` (the
    folder the Markdown will be in; default: the current directory). An image that cannot be
    saved is left out of the result, so its caption or description stands in, and a warning
    on the document says how many were left out and why.
    """
    urls = image_urls(doc)
    if not urls:
        return {}
    folder = Path(folder).expanduser()
    base = Path(relative_to).expanduser() if relative_to is not None else Path.cwd()
    stem = slugify(stem)
    links: dict[str, str] = {}
    skipped: Counter = Counter()
    total = 0
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        doc.warnings.append(f"no images were saved: cannot create {folder} ({exc.strerror or exc})")
        return {}
    for number, url in enumerate(urls, 1):
        try:
            if number > MAX_IMAGES:
                raise _Skip(f"more than {MAX_IMAGES} images")
            if total >= MAX_TOTAL_BYTES:
                raise _Skip(f"more than {MAX_TOTAL_BYTES >> 20} MB in all")
            data = _read(url, doc.source_url, fetcher)
            kind = sniff(data)
            if kind is None:
                raise _Skip("not a PNG, JPEG, GIF or WebP file")
            extension, width, height = kind
            if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE and width * height <= MAX_PIXELS):
                raise _Skip("implausible picture size")
            target = folder / f"{stem}-{number:03d}.{extension}"
            try:
                _write(target, data)
            except OSError as exc:
                raise _Skip("could not be written") from exc
            total += len(data)
            links[url] = _link(target, base)
            log(f"saved {target.name} ({width}×{height})")
        except _Skip as reason:
            skipped[str(reason)] += 1
            log(f"image not saved ({reason}): {url}")
    if skipped:
        reasons = "; ".join(f"{count} {reason}" for reason, count in skipped.items())
        doc.warnings.append(
            f"{sum(skipped.values())} of {len(urls)} images were not saved ({reasons}); "
            "their caption or description stands in"
        )
    return links
