from __future__ import annotations

import asyncio
import logging
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .config import MAX_HTML_BYTES, PER_HOST_DELAY_SECONDS, USER_AGENT

logger = logging.getLogger(__name__)

_TRANSIENT_STATUS_CODES = {502, 503, 504}
_STRIP_RESPONSE_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}


class PoliteFetcher:
    """Shared HTTP client wrapper that checks robots.txt and spaces host requests."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        delay_seconds: float = PER_HOST_DELAY_SECONDS,
        max_retries: int = 2,
    ) -> None:
        self.client = client
        self.delay_seconds = delay_seconds
        self.max_retries = max_retries
        self._robots: dict[str, RobotFileParser | None] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._last_request: dict[str, float] = {}
        self._rate_limited_hosts: set[str] = set()

    def is_rate_limited(self, url: str) -> bool:
        host = urlsplit(url).netloc.lower()
        return host in self._rate_limited_hosts

    @staticmethod
    def _origin(url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return ""
        return f"{parts.scheme}://{parts.netloc}"

    async def _robots_parser(self, url: str) -> RobotFileParser | None:
        origin = self._origin(url)
        if not origin:
            return None
        if origin in self._robots:
            return self._robots[origin]
        lock = self._robots_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin in self._robots:
                return self._robots[origin]
            parser = RobotFileParser()
            robots_url = f"{origin}/robots.txt"
            try:
                response = await self.client.get(robots_url, follow_redirects=True)
                if response.status_code in (401, 403) or response.status_code >= 500:
                    logger.debug("robots.txt denied/error (%s) for %s", response.status_code, origin)
                    self._robots[origin] = None
                    return None
                if response.status_code in (404, 410):
                    # Missing robots.txt means crawling is allowed; an unparsed
                    # RobotFileParser defaults to disallowing everything.
                    parser.allow_all = True
                    self._robots[origin] = parser
                    return parser
                response.raise_for_status()
                parser.set_url(robots_url)
                parser.parse(response.text.splitlines())
                self._robots[origin] = parser
                return parser
            except (httpx.HTTPError, ValueError) as error:
                # Fail closed when robots.txt could not be checked.
                logger.debug("robots.txt fetch failed for %s: %s", origin, error)
                self._robots[origin] = None
                return None

    async def allowed(self, url: str) -> bool:
        parser = await self._robots_parser(url)
        if parser is None:
            return False
        return parser.can_fetch(USER_AGENT, url)

    async def get(
        self,
        url: str,
        *,
        max_bytes: int | None = MAX_HTML_BYTES,
    ) -> httpx.Response | None:
        if not self._origin(url):
            return None
        if not await self.allowed(url):
            logger.debug("Blocked by robots.txt: %s", url)
            return None
        host = urlsplit(url).netloc.lower()
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            for attempt in range(self.max_retries + 1):
                elapsed = time.monotonic() - self._last_request.get(host, 0.0)
                if elapsed < self.delay_seconds:
                    await asyncio.sleep(self.delay_seconds - elapsed)
                try:
                    async with self.client.stream("GET", url, follow_redirects=True) as response:
                        if response.status_code == 429:
                            self._rate_limited_hosts.add(host)
                            logger.warning("HTTP 429 (rate-limited) for %s", url)
                            return None
                        if response.status_code == 403:
                            logger.warning("HTTP 403 (blocked) for %s", url)
                            return None
                        if response.status_code in _TRANSIENT_STATUS_CODES and attempt < self.max_retries:
                            await asyncio.sleep(1.0 * (attempt + 1))
                            continue
                        response.raise_for_status()
                        content_length = response.headers.get("content-length")
                        if max_bytes is not None and content_length and content_length.isdigit():
                            if int(content_length) > max_bytes:
                                return None
                        chunks: list[bytes] = []
                        size = 0
                        async for chunk in response.aiter_bytes():
                            size += len(chunk)
                            if max_bytes is not None and size > max_bytes:
                                return None
                            chunks.append(chunk)
                        body = b"".join(chunks)
                        # aiter_bytes() already decodes content-encoding (e.g. gzip/br);
                        # strip encoding/length headers so httpx.Response does not double-decode.
                        clean_headers = httpx.Headers(
                            [
                                (k, v)
                                for k, v in response.headers.multi_items()
                                if k.lower() not in _STRIP_RESPONSE_HEADERS
                            ]
                        )
                        return httpx.Response(
                            status_code=response.status_code,
                            headers=clean_headers,
                            content=body,
                            request=response.request,
                        )
                except httpx.HTTPStatusError:
                    return None
                except (httpx.HTTPError, ValueError) as error:
                    if attempt < self.max_retries:
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    logger.debug("HTTP error fetching %s: %s", url, error)
                    return None
                finally:
                    self._last_request[host] = time.monotonic()
        return None
