"""The keys that Keycloak signs passes with. Anyone can send a pass, so junk must cost little."""

import asyncio
import json
import logging
import time
from typing import Any

import httpx2
import jwt

LONGEST_ANSWER = 100_000  # bytes. Keycloak sends about 3,000

log = logging.getLogger(__name__)


class Keys:
    """Fetches the keys when they are needed, and remembers them for a while.

    Everything runs on the server's event loop, so nothing here needs a lock.
    """

    def __init__(
        self,
        url: str,
        pause: float = 30,
        limit: float = 5,
        refresh: float = 120,
        keep: float = 300,
    ) -> None:
        self._url = url
        self._pause = pause  # seconds from one attempt to the next, also after a failed one
        self._limit = limit  # seconds for a whole fetch, however slowly the answer comes in
        self._refresh = refresh  # keys older than this are still used, and fetched again
        self._keep = keep  # keys older than this are not used, so without Keycloak nobody gets in
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = float("-inf")
        self._tried_at = float("-inf")
        self._fetch: asyncio.Task[None] | None = None

    async def find(self, kid: str) -> jwt.PyJWK | None:
        age = time.monotonic() - self._fetched_at
        if age > self._keep:
            self._keys = {}
        started = (kid not in self._keys or age > self._refresh) and self._start_fetch()

        # Only the one who started a fetch waits for it, so a flood of junk is refused at once.
        # Without any keys everyone waits, because then a good pass looks like junk too.
        if kid not in self._keys and self._fetch and (started or not self._keys):
            await asyncio.wait([self._fetch])  # unlike a plain await, leaving does not stop it
        return self._keys.get(kid)

    def _start_fetch(self) -> bool:
        """One at a time, and not again before the pause is over."""
        now = time.monotonic()
        if now - self._tried_at < self._pause or (self._fetch and not self._fetch.done()):
            return False
        self._tried_at = now
        self._fetch = asyncio.create_task(self._replace_keys(now))
        return True

    async def _replace_keys(self, now: float) -> None:
        try:
            async with asyncio.timeout(self._limit):
                answer = await self._download()
            self._keys = _signing_keys(json.loads(answer)["keys"])
            self._fetched_at = now
        except Exception as error:
            log.warning("The keys could not be fetched: %s", type(error).__name__)

    async def _download(self) -> bytes:
        answer = b""
        headers = {"Accept-Encoding": "identity"}  # a packed answer could unpack to any size
        # No time limit here, because `limit` counts. No proxy either: the keys come from Keycloak.
        async with (
            httpx2.AsyncClient(timeout=None, trust_env=False) as http,
            http.stream("GET", self._url, headers=headers) as response,
        ):
            response.raise_for_status()
            async for part in response.aiter_raw():
                answer += part
                if len(answer) > LONGEST_ANSWER:
                    raise ValueError("the answer is too long")
        return answer


def _signing_keys(published: list[dict[str, Any]]) -> dict[str, jwt.PyJWK]:
    keys = {}
    for key in published:
        if key.get("alg") == "RS256" and key.get("use") == "sig":
            try:
                keys[key["kid"]] = jwt.PyJWK(key)
            except (KeyError, jwt.PyJWTError) as error:  # the other keys may still be good
                log.warning("A published key could not be read: %s", type(error).__name__)
    return keys
