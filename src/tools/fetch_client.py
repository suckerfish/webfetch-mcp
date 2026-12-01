"""Core web fetch client using curl_cffi for browser TLS fingerprinting and trafilatura for extraction."""

import asyncio
import logging

import trafilatura
from curl_cffi.requests import AsyncSession, Response

from ..models.fetch import FetchMetadata, FetchResult, RawFetchResult

logger = logging.getLogger(__name__)

RAW_HTML_MAX_BYTES = 500_000

# Primary attempt: Safari TLS fingerprint with curl_cffi's matching default headers.
# Safari passes more bot checks than Chrome impersonation (51% vs 34% on the
# sharp-search bot test set). Do not override the headers: a User-Agent that
# disagrees with the TLS fingerprint is itself a bot signal.
PRIMARY_IMPERSONATE = "safari"

# Fallback attempts when the primary one is blocked: the link-preview bots of
# Slack and iMessage. Many sites allow these so that shared links unfurl.
FALLBACK_USER_AGENTS = (
    "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_11_1) AppleWebKit/601.2.4 (KHTML, like Gecko) "
    "Version/9.0.1 Safari/601.2.4 facebookexternalhit/1.1 Facebot Twitterbot/1.0",
)

# Status codes that bot-detection systems use for a refusal or a challenge.
# 202 and 405 are AWS WAF's challenge and CAPTCHA.
BLOCK_STATUSES = {202, 401, 403, 405, 429}

# Markers of challenge pages that answer with HTTP 200. Checked only on small
# bodies, because a challenge page is small and a real page may mention these.
CHALLENGE_MARKERS = {
    b'id="anubis_version"': "Anubis",
    b'id="sec-if-cpt-container"': "Akamai",
    b"<title>Just a moment...</title>": "Cloudflare",
    b"captcha-delivery.com": "DataDome",
    b'id="px-captcha"': "PerimeterX",
}
CHALLENGE_MAX_BYTES = 100_000


class FetchError(Exception):
    """The page could not be read. The message says why, for the model."""


class BlockedError(FetchError):
    """The site answered with a bot check or a refusal."""


def check_response(response: Response) -> None:
    """Raise BlockedError or FetchError if the response is not usable page content."""
    status = response.status_code
    if status in BLOCK_STATUSES:
        raise BlockedError(f"blocked by the site (HTTP {status})")
    body = response.content
    if len(body) <= CHALLENGE_MAX_BYTES:
        for marker, system in CHALLENGE_MARKERS.items():
            if marker in body:
                raise BlockedError(f"blocked by a {system} bot check (HTTP {status})")
    if status >= 400:
        raise FetchError(f"HTTP {status}")


class WebFetchClient:
    """Fetches web pages with a browser TLS fingerprint and extracts article content."""

    async def fetch_and_extract(
        self,
        url: str,
        output_format: str = "markdown",
        favor_precision: bool = False,
        favor_recall: bool = False,
        include_links: bool = False,
        include_images: bool = False,
        include_tables: bool = True,
        timeout: int = 30,
    ) -> FetchResult:
        """Fetch a URL and extract article content using trafilatura.

        Raises:
            FetchError: The page is blocked, returned an HTTP error, or could not load.
        """
        response = await self._fetch(url, timeout=timeout)
        html = response.text

        # trafilatura is sync and CPU-bound. Run it off the event loop so one
        # large page does not stall concurrent fetches.
        content, meta = await asyncio.to_thread(
            self._extract,
            html,
            output_format=output_format,
            favor_precision=favor_precision,
            favor_recall=favor_recall,
            include_links=include_links,
            include_images=include_images,
            include_tables=include_tables,
        )

        metadata = FetchMetadata(
            title=meta.title if meta else None,
            author=meta.author if meta else None,
            date=meta.date if meta else None,
            sitename=meta.sitename if meta else None,
            url=url,
        )

        return FetchResult(
            content=content or "",
            metadata=metadata,
            output_format=output_format,
        )

    @staticmethod
    def _extract(
        html: str,
        output_format: str,
        favor_precision: bool,
        favor_recall: bool,
        include_links: bool,
        include_images: bool,
        include_tables: bool,
    ) -> tuple[str | None, object | None]:
        """Run trafilatura extraction. Sync and CPU-bound — call via a thread."""
        content = trafilatura.extract(
            html,
            output_format=output_format,
            favor_precision=favor_precision,
            favor_recall=favor_recall,
            include_links=include_links,
            include_images=include_images,
            include_tables=include_tables,
        )
        return content, trafilatura.extract_metadata(html)

    async def fetch_raw(self, url: str, timeout: int = 30) -> RawFetchResult:
        """Fetch a URL and return raw HTML (truncated at 500KB).

        Raises:
            FetchError: The page is blocked, returned an HTTP error, or could not load.
        """
        response = await self._fetch(url, timeout=timeout)
        text = response.text
        return RawFetchResult(
            html=text[:RAW_HTML_MAX_BYTES],
            status_code=response.status_code,
            url=str(response.url),
            content_length=len(text),
        )

    async def _fetch(self, url: str, timeout: int = 30) -> Response:
        """Fetch as Safari; if blocked, retry as each link-preview bot.

        Returns the first usable response. Raises the primary attempt's error if
        every attempt fails, because that one is the most informative.
        """
        attempts = [{"impersonate": PRIMARY_IMPERSONATE}] + [
            {"headers": {"User-Agent": agent}} for agent in FALLBACK_USER_AGENTS
        ]
        first_error: FetchError | None = None
        for index, session_args in enumerate(attempts):
            try:
                response = await self._get(url, timeout, session_args)
                check_response(response)
            except FetchError as error:
                logger.info("Attempt %d for %s failed: %s", index, url, error)
                first_error = first_error or error
                # Only a block is worth another user agent. A 404 stays a 404.
                if not isinstance(error, BlockedError):
                    raise
                continue
            logger.info(
                "Fetched %s on attempt %d — status %d, %d bytes",
                url, index, response.status_code, len(response.content),
            )
            return response
        raise first_error

    @staticmethod
    async def _get(url: str, timeout: int, session_args: dict) -> Response:
        try:
            async with AsyncSession(**session_args) as session:
                return await session.get(url, timeout=timeout, allow_redirects=True)
        except Exception as error:
            raise FetchError(f"could not load the page: {error}") from error
