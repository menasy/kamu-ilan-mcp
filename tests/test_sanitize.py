"""Which addresses are shown to the user as links."""

import pytest

from kamu_ilan_mcp.sanitize import safe_link


@pytest.mark.parametrize(
    "url",
    [
        "https://osym.gov.tr/kpss-20262-tercih-kilavuzu",
        "https://dokuman.osym.gov.tr/web/2026/12/tablo.pdf",
        "https://ais.osym.gov.tr/",
    ],
)
def test_osym_addresses_are_links(url: str) -> None:
    assert safe_link(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://osym.gov.tr/x",
        "https://osym.gov.tr.example.com/x",
        "https://sahteosym.gov.tr/x",
        "https://osym.gov.tr@example.com/x",
        "https://example.com@osym.gov.tr/x",
        "https://osym.gov.tr:8443/x",
        "https://ösym.gov.tr/x",
        "https://evil..osym.gov.tr/x",
        "https://.osym.gov.tr/x",
    ],
)
def test_lookalikes_are_not_links(url: str) -> None:
    assert safe_link(url) != url
