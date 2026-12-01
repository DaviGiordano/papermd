from __future__ import annotations

from pathlib import Path

import pytest

from papermd.fetch import Response

FIXTURES = Path(__file__).parent / "fixtures"


class FakeFetcher:
    """Stands in for the network: maps URL -> (status, fixture file, final URL)."""

    def __init__(self, routes: dict[str, tuple], tmp_path: Path) -> None:
        self.routes = routes
        self.tmp_path = tmp_path
        self.requested: list[str] = []

    def get(self, url: str, *, max_age=None, accept=None, **limits) -> Response:
        self.requested.append(url)
        status, fixture, final_url = self.routes.get(url, (404, None, url))
        if fixture is None:
            path = self.tmp_path / "empty"
            path.write_bytes(b"")
            content_type = "text/html"
        else:
            path = FIXTURES / fixture
            content_type = "application/pdf" if fixture.endswith(".pdf") else "text/html"
        return Response(url, final_url or url, status, content_type, path, False)


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


@pytest.fixture
def fake_fetcher(tmp_path):
    def build(routes: dict[str, tuple]) -> FakeFetcher:
        return FakeFetcher(routes, tmp_path)

    return build
