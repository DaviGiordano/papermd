"""Polite, cached HTTP access.

Everything fetched is stored on disk, so re-running the tool on the same paper
does not hit arXiv again. Versioned arXiv URLs never change and are cached
forever; unversioned ones expire.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests
from platformdirs import user_cache_dir
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from ._version import __version__

USER_AGENT = f"papermd/{__version__} (research-article text extractor; python-requests)"
DAY = 86400.0
MAX_BYTES = 300 * 1024 * 1024
# arXiv asks API clients to wait three seconds between calls.
MIN_INTERVAL = {"export.arxiv.org": 3.0}
DEFAULT_INTERVAL = 0.5
MAX_RETRY_AFTER = 60.0  # never let a server park us for longer than this between retries
TOTAL_TIMEOUT = 300.0  # whole download, however slowly the bytes trickle in


class FetchError(RuntimeError):
    pass


class _CappedRetry(Retry):
    """Retry that honours Retry-After, but only up to MAX_RETRY_AFTER seconds."""

    def get_retry_after(self, response):
        value = super().get_retry_after(response)
        return None if value is None else min(value, MAX_RETRY_AFTER)


def _private_dir(path: Path) -> None:
    """Create `path` (and missing parents) readable by this user only."""
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for folder in reversed(missing):
        folder.mkdir(mode=0o700, exist_ok=True)


def _write_atomic(target: Path, data: bytes) -> None:
    """Write via an exclusive temp file and rename: never follows a planted symlink."""
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


@dataclass
class Response:
    url: str
    final_url: str
    status: int
    content_type: str
    path: Path
    from_cache: bool

    @property
    def content(self) -> bytes:
        return self.path.read_bytes() if self.path.exists() else b""

    @property
    def is_pdf(self) -> bool:
        if "pdf" in self.content_type.lower():
            return True
        try:
            with self.path.open("rb") as handle:
                return b"%PDF-" in handle.read(1024)
        except OSError:
            return False


class Fetcher:
    def __init__(
        self,
        cache_dir: str | os.PathLike | None = None,
        *,
        use_cache: bool = True,
        refresh: bool = False,
        timeout: float = 30.0,
    ) -> None:
        self.refresh = refresh
        self.timeout = timeout
        self.persistent = use_cache
        if use_cache:
            self.cache_dir = Path(cache_dir) if cache_dir else Path(user_cache_dir("papermd"))
        else:
            # Downloads still need to live somewhere while we read them.
            self.cache_dir = Path(tempfile.mkdtemp(prefix="papermd-"))
            atexit.register(shutil.rmtree, self.cache_dir, ignore_errors=True)
        self._session: requests.Session | None = None
        self._last_hit: dict[str, float] = {}
        self._unreachable: dict[str, str] = {}  # host -> reason; fail fast for the rest of the run

    # -- plumbing ---------------------------------------------------------
    @property
    def session(self) -> requests.Session:
        if self._session is None:
            session = requests.Session()
            retry = _CappedRetry(
                total=3,
                connect=1,
                backoff_factor=1.5,
                status_forcelist=(429, 500, 502, 503, 504),
                allowed_methods=("GET",),
                respect_retry_after_header=True,
                raise_on_status=False,
            )
            adapter = HTTPAdapter(max_retries=retry)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            session.headers["User-Agent"] = USER_AGENT
            self._session = session
        return self._session

    def _paths(self, url: str) -> tuple[Path, Path]:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        folder = self.cache_dir / "http" / digest[:2]
        return folder / digest, folder / f"{digest}.json"

    def _throttle(self, host: str) -> None:
        wait = MIN_INTERVAL.get(host, DEFAULT_INTERVAL) - (time.monotonic() - self._last_hit.get(host, 0.0))
        if host in self._last_hit and wait > 0:
            time.sleep(wait)
        self._last_hit[host] = time.monotonic()

    def _cached(self, url: str, max_age: float | None) -> Response | None:
        body, meta_path = self._paths(url)
        if self.refresh or not meta_path.exists():
            return None
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        age = time.time() - meta.get("fetched_at", 0)
        limit = max_age
        if meta.get("status") != 200:  # negative entries (404s) never live long
            limit = DAY if limit is None else min(limit, DAY)
        if limit is not None and age > limit:
            return None
        if meta.get("status") == 200 and not body.exists():
            return None
        return Response(url, meta.get("final_url", url), meta["status"], meta.get("content_type", ""), body, True)

    # -- public -----------------------------------------------------------
    def get(
        self,
        url: str,
        *,
        max_age: float | None = DAY,
        accept: str | None = None,
        max_bytes: int = MAX_BYTES,
        follow_redirects: bool = True,
    ) -> Response:
        """GET `url`. `max_age=None` means "cache forever". Never raises on HTTP status.

        `follow_redirects=False` returns a 3xx answer as it is, for a request that must not
        leave the host it names. A cached answer is returned whatever these limits are: the
        caller checks `final_url` and the size of what it gets.
        """
        cached = self._cached(url, max_age)
        if cached is not None:
            return cached

        host = urlparse(url).hostname or ""
        if host in self._unreachable:
            raise FetchError(f"could not reach {host}: {self._unreachable[host]}")
        body, meta_path = self._paths(url)
        _private_dir(body.parent)
        self._throttle(host)
        headers = {"Accept": accept} if accept else {}
        # Exclusive create (O_EXCL, mode 0600): a file or symlink planted under a predictable
        # name in a shared cache directory cannot be written through.
        fd, tmp_name = tempfile.mkstemp(dir=body.parent, prefix=body.name + ".", suffix=".part")
        tmp = Path(tmp_name)
        limit = max(TOTAL_TIMEOUT, self.timeout)
        deadline = time.monotonic() + limit
        try:
            with os.fdopen(fd, "wb") as handle, self.session.get(
                url, timeout=self.timeout, stream=True, headers=headers, allow_redirects=follow_redirects
            ) as resp:
                status, final_url = resp.status_code, resp.url
                if urlparse(url).scheme == "https" and urlparse(final_url).scheme != "https":
                    raise FetchError(f"{url}: refusing a redirect from https to {final_url}")
                content_type = resp.headers.get("Content-Type", "")
                declared = resp.headers.get("Content-Length", "")
                too_big = f"{url}: response larger than {max_bytes / (1 << 20):g} MB, giving up"
                if status == 200 and declared.isdigit() and int(declared) > max_bytes:
                    raise FetchError(too_big)
                size = 0
                if status == 200:
                    for chunk in _chunks(resp):
                        size += len(chunk)
                        if size > max_bytes:
                            raise FetchError(too_big)
                        if time.monotonic() > deadline:
                            raise FetchError(f"{url}: download took longer than {limit:.0f} s, giving up")
                        handle.write(chunk)
        except requests.RequestException as exc:
            tmp.unlink(missing_ok=True)
            if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
                self._unreachable[host] = _short(exc)
            raise FetchError(f"could not reach {host}: {_short(exc)}") from exc
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, body)
        if status in (200, 404):
            meta = {"url": url, "final_url": final_url, "status": status, "content_type": content_type, "fetched_at": time.time()}
            _write_atomic(meta_path, json.dumps(meta).encode("utf-8"))
        return Response(url, final_url, status, content_type, body, False)


def _chunks(resp):
    """The body in pieces as they arrive. `iter_content(n)` waits until it has n bytes, so a
    server sending one byte at a time could hold a single read for days and the deadline
    would never be looked at; `read1` returns what one read of the socket gave."""
    read1 = getattr(getattr(resp, "raw", None), "read1", None)
    if read1 is None:  # urllib3 1.x
        return resp.iter_content(chunk_size=1 << 16)
    return iter(lambda: read1(1 << 16, decode_content=True), b"")


def _short(exc: Exception) -> str:
    text = str(exc)
    for marker in ("ProxyError", "NameResolutionError", "ConnectTimeoutError", "ReadTimeoutError", "SSLError"):
        if marker in text:
            return {"ProxyError": "blocked by proxy", "NameResolutionError": "DNS lookup failed"}.get(marker, marker)
    return text if len(text) < 200 else text[:200] + "…"
