"""Tests for the public-address guard and output paging (no external network)."""

import pytest

from src.tools.fetch_client import PAGE_CHARS, FetchError, WebFetchClient, page_of
from src.tools.url_guard import UnsafeURLError, is_public, resolve_public


class TestIsPublic:
    @pytest.mark.parametrize("ip", [
        "127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1",
        "100.64.0.1",         # CGNAT / Tailscale
        "169.254.169.254",    # cloud metadata
        "::1", "fe80::1", "fd00::1",
        "::ffff:127.0.0.1",   # IPv4-mapped loopback
        "64:ff9b::a00:1",     # NAT64 of 10.0.0.1
        "0.0.0.0", "224.0.0.1",
    ])
    def test_private_addresses_refused(self, ip):
        assert not is_public(ip)

    @pytest.mark.parametrize("ip", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
    def test_public_addresses_allowed(self, ip):
        assert is_public(ip)


class TestResolvePublic:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("url", [
        "http://localhost/", "http://127.0.0.1:8080/", "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
    ])
    async def test_internal_urls_refused(self, url):
        with pytest.raises(UnsafeURLError):
            await resolve_public(url)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/", "gopher://x/"])
    async def test_non_http_refused(self, url):
        with pytest.raises(UnsafeURLError, match="not an http"):
            await resolve_public(url)

    @pytest.mark.asyncio
    async def test_public_ip_pinned(self):
        assert await resolve_public("https://1.1.1.1/") == "1.1.1.1:443:1.1.1.1"

    @pytest.mark.asyncio
    async def test_override_allows_private(self, monkeypatch):
        monkeypatch.setenv("WEBFETCH_ALLOW_PRIVATE", "1")
        assert await resolve_public("http://127.0.0.1:8080/") == "127.0.0.1:8080:127.0.0.1"

    @pytest.mark.asyncio
    async def test_client_refuses_localhost(self):
        with pytest.raises(FetchError, match="refused"):
            await WebFetchClient()._fetch("http://127.0.0.1/")


class TestPaging:
    def test_short_text_single_page(self):
        assert page_of("hello", 0) == ("hello", None)

    def test_empty_text(self):
        assert page_of("", 0) == ("", None)

    def test_long_text_pages(self):
        text = "a" * PAGE_CHARS + "b" * 10
        first, next_offset = page_of(text, 0)
        assert len(first) == PAGE_CHARS and next_offset == PAGE_CHARS
        assert page_of(text, next_offset) == ("b" * 10, None)

    @pytest.mark.parametrize("offset", [-1, 5, 100])
    def test_offset_out_of_range(self, offset):
        with pytest.raises(FetchError, match="out of range"):
            page_of("hello", offset)


class FakeRedirectSession:
    """Answers every GET with a redirect to an internal address."""

    def __init__(self, **kwargs):
        self.curl_options = {}
        self.requested = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kwargs):
        self.requested.append(url)
        response = type("R", (), {})()
        response.status_code = 302
        response.headers = {"location": "http://169.254.169.254/latest/meta-data/"}
        return response


class TestRedirects:
    @pytest.mark.asyncio
    async def test_redirect_to_internal_address_refused(self, monkeypatch):
        sessions = []

        def make_session(**kwargs):
            sessions.append(FakeRedirectSession(**kwargs))
            return sessions[-1]

        monkeypatch.setattr("src.tools.fetch_client.AsyncSession", make_session)
        with pytest.raises(FetchError, match="refused.*169.254.169.254"):
            await WebFetchClient._get("http://93.184.215.14/", 5, {})
        # The public first hop was requested; the internal target never was.
        assert sessions[0].requested == ["http://93.184.215.14/"]
