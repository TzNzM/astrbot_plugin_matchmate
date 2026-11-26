"""Small bounded asynchronous client for public upstream endpoints."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from urllib.parse import urlsplit

import aiohttp

ALLOWED_HOSTS = {
    "site.api.espn.com",
    "site.web.api.espn.com",
    "api.dongqiudi.com",
    "m.dongqiudi.com",
}


class SourceError(Exception):
    """An upstream request failed or returned unusable data."""


class JsonClient:
    def __init__(self, timeout: int = 15):
        self.timeout = timeout
        self.session: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[float, Any]] = {}
        self._semaphore = asyncio.Semaphore(4)
        self._blocked_until: dict[str, float] = {}

    async def get(self, url: str, *, ttl: int = 0) -> Any:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
            raise SourceError("Unsupported upstream URL")
        now = time.time()
        if self._blocked_until.get(parts.hostname, 0) > now:
            raise SourceError("Upstream access is cooling down")
        cached = self._cache.get(url)
        if ttl and cached and now - cached[0] < ttl:
            return cached[1]
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers={"User-Agent": "MatchMate/0.1 (+AstrBot football companion)"},
                trust_env=True,
            )
        try:
            async with self._semaphore:
                async with self.session.get(url, allow_redirects=False) as response:
                    if response.status in {403, 429}:
                        retry = response.headers.get(
                            "Retry-After", "300" if response.status == 403 else "60"
                        )
                        seconds = min(300, max(15, int(retry) if retry.isdigit() else 60))
                        self._blocked_until[parts.hostname] = time.time() + seconds
                    if response.status != 200:
                        raise SourceError(f"Upstream HTTP {response.status}: {parts.hostname}")
                    # Stream in bounded chunks: read(n) is not guaranteed to read n bytes.
                    chunks, size = [], 0
                    async for chunk in response.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > 4 * 1024 * 1024:
                            raise SourceError("Upstream response exceeds 4 MiB")
                        chunks.append(chunk)
                    result = json.loads(b"".join(chunks))
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise SourceError(
                f"Invalid response from {parts.hostname}: {type(exc).__name__}"
            ) from exc
        if ttl:
            if len(self._cache) > 150:
                self._cache.clear()
            self._cache[url] = (time.time(), result)
        return result

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
