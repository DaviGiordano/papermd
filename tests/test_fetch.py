"""Cache and download hardening, with a fake HTTP session (no network)."""
import os
import stat

import pytest

from papermd import fetch as fetch_module
from papermd.fetch import FetchError, Fetcher, _CappedRetry


class FakeResponse:
    def __init__(self, url, *, status=200, body=b"%PDF-1.5 hello", headers=None, chunks=None):
        self.url, self.status_code = url, status
        self.headers = {"Content-Type": "application/pdf", **(headers or {})}
        self._chunks = chunks if chunks is not None else [body]

    def iter_content(self, chunk_size=1):
        yield from self._chunks

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, response):
        self.response = response

    def get(self, url, **kwargs):
        return self.response(url) if callable(self.response) else self.response


def fetcher_with(tmp_path, response):
    fetcher = Fetcher(tmp_path / "cache")
    fetcher._session = FakeSession(response)
    return fetcher


def test_cache_directories_are_private(tmp_path):
    fetcher = fetcher_with(tmp_path, lambda url: FakeResponse(url))
    response = fetcher.get("https://arxiv.org/pdf/1706.03762v7")
    assert response.content.startswith(b"%PDF")
    for folder in (tmp_path / "cache", response.path.parent):
        assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700


def test_planted_symlinks_are_not_written_through(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    fetcher = fetcher_with(tmp_path, lambda url: FakeResponse(url))
    url = "https://arxiv.org/pdf/1706.03762v7"
    body, meta = fetcher._paths(url)
    body.parent.mkdir(parents=True)
    meta.symlink_to(victim)  # an attacker sharing the cache directory plants these
    (body.parent / f"{body.name}.{os.getpid()}.part").symlink_to(victim)
    fetcher.get(url)
    assert victim.read_text() == "precious"
    assert not meta.is_symlink() and not body.is_symlink()


def test_https_to_http_redirect_is_refused(tmp_path):
    fetcher = fetcher_with(tmp_path, FakeResponse("http://evil.example/paper.pdf"))
    with pytest.raises(FetchError, match="refusing a redirect"):
        fetcher.get("https://arxiv.org/pdf/1706.03762v7")
    assert not list((tmp_path / "cache").rglob("*.part"))


def test_declared_oversize_is_refused_before_download(tmp_path):
    big = str(fetch_module.MAX_BYTES + 1)
    fetcher = fetcher_with(tmp_path, lambda url: FakeResponse(url, headers={"Content-Length": big}, chunks=[]))
    with pytest.raises(FetchError, match="larger than"):
        fetcher.get("https://arxiv.org/pdf/1706.03762v7")


def test_trickling_download_hits_the_deadline(tmp_path, monkeypatch):
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(fetch_module.time, "monotonic", lambda: float(next(clock)))
    fetcher = fetcher_with(tmp_path, lambda url: FakeResponse(url, chunks=[b"x"] * 50))
    with pytest.raises(FetchError, match="took longer"):
        fetcher.get("https://arxiv.org/pdf/1706.03762v7")


def test_retry_after_is_capped():
    class Resp:
        headers = {"Retry-After": "999999"}

        def getheader(self, name, default=None):
            return self.headers.get(name, default)

    assert _CappedRetry().get_retry_after(Resp()) == fetch_module.MAX_RETRY_AFTER
