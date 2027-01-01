import asyncio
import inspect
import time
from typing import Any

import pytest

from invoice_mcp.keys import Keys
from tests.conftest import OTHER_KEY, KeyServer, published


def keys_from(server: KeyServer, **times: float) -> Keys:
    """Long times, except for the one that a test is about."""
    return Keys(server.url, **({"pause": 60, "limit": 5, "refresh": 60, "keep": 60} | times))


async def test_a_flood_of_unknown_keys_asks_once(key_server: KeyServer) -> None:
    keys = keys_from(key_server)
    found = await asyncio.gather(*(keys.find(f"junk-{number}") for number in range(50)))
    assert found == [None] * 50
    assert await keys.find("junk") is None
    assert key_server.asked == 1


async def test_a_failed_attempt_counts_for_the_pause_too(key_server: KeyServer) -> None:
    key_server.status = 500
    keys = keys_from(key_server)
    for number in range(5):
        assert await keys.find(f"junk-{number}") is None
    assert key_server.asked == 1


async def test_everyone_who_comes_first_gets_the_key(key_server: KeyServer) -> None:
    """With no keys yet nobody can be told apart, so they wait for the same fetch."""
    keys = keys_from(key_server)
    found = await asyncio.gather(*(keys.find("test") for _ in range(5)))
    assert None not in found
    assert key_server.asked == 1


async def test_a_known_key_answers_at_once_while_a_fetch_hangs(key_server: KeyServer) -> None:
    keys = keys_from(key_server, pause=0)
    await keys.find("test")
    key_server.drips = True
    first = asyncio.create_task(keys.find("junk"))
    await asyncio.sleep(0.05)
    assert key_server.asked == 2

    started = time.monotonic()
    assert await keys.find("test") is not None
    assert await keys.find("more-junk") is None
    assert time.monotonic() - started < 0.1
    assert not first.done()
    assert key_server.asked == 2
    key_server.drips = False
    await first


async def test_a_fetch_that_drips_is_stopped(key_server: KeyServer) -> None:
    key_server.drips = True
    started = time.monotonic()
    assert await keys_from(key_server, limit=0.2).find("test") is None
    assert time.monotonic() - started < 1


async def test_a_caller_who_leaves_does_not_stop_the_fetch_for_others(
    key_server: KeyServer,
) -> None:
    key_server.drips = True
    keys = keys_from(key_server)
    leaves = asyncio.create_task(keys.find("test"))
    await asyncio.sleep(0.05)
    stays = asyncio.create_task(keys.find("test"))
    await asyncio.sleep(0.05)
    leaves.cancel()
    await asyncio.sleep(0.05)
    assert not stays.done()
    key_server.drips = False
    await stays
    assert key_server.asked == 1


async def test_an_answer_that_is_too_long_does_not_count(key_server: KeyServer) -> None:
    key_server.answer = b" " * 200_000 + key_server.answer
    assert await keys_from(key_server).find("test") is None


async def test_a_new_key_works_after_the_pause(key_server: KeyServer) -> None:
    keys = keys_from(key_server, pause=0.1)
    await keys.find("test")
    key_server.publish(published(), published(OTHER_KEY, kid="new"))
    assert await keys.find("new") is None
    await asyncio.sleep(0.12)
    assert await keys.find("new") is not None
    assert await keys.find("test") is not None


async def test_a_key_that_is_taken_away_stops_working(key_server: KeyServer) -> None:
    """Only the old key is used, so nothing but its age can start a new fetch."""
    keys = keys_from(key_server, pause=0, refresh=0.1)
    await keys.find("test")
    key_server.publish(published(OTHER_KEY, kid="new"))
    await asyncio.sleep(0.12)
    await keys.find("test")  # this one starts the fetch, and does not wait for it
    await asyncio.sleep(0.1)
    assert await keys.find("test") is None


async def test_old_keys_outlive_a_failed_refresh_but_not_for_long(key_server: KeyServer) -> None:
    keys = keys_from(key_server, pause=0, refresh=0.05, keep=0.3)
    await keys.find("test")
    key_server.status = 500
    await asyncio.sleep(0.1)
    assert await keys.find("test") is not None
    await asyncio.sleep(0.25)
    assert key_server.asked > 1
    assert await keys.find("test") is None

    key_server.status = 200
    assert await keys.find("test") is not None


@pytest.mark.parametrize(
    "changes",
    [{"use": "enc"}, {"alg": "RS512"}, {"alg": "RSA-OAEP"}, {"alg": None}, {"use": None}],
    ids=str,
)
async def test_only_keys_for_signing_with_rs256_count(
    key_server: KeyServer, changes: dict[str, Any]
) -> None:
    key_server.publish(published(OTHER_KEY, kid="wrong", **changes), published())
    keys = keys_from(key_server)
    assert await keys.find("test") is not None
    assert await keys.find("wrong") is None


@pytest.mark.parametrize("missing", ["n", "kid"])
async def test_a_broken_key_does_not_take_the_good_ones_with_it(
    key_server: KeyServer, missing: str
) -> None:
    broken = published(OTHER_KEY, kid="broken")
    del broken[missing]
    key_server.publish(broken, published())
    assert await keys_from(key_server).find("test") is not None


async def test_the_keys_are_asked_for_directly(
    key_server: KeyServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever runs a proxy must not be able to hand us other keys."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")
    assert await keys_from(key_server).find("test") is not None


def test_the_times_are_the_ones_the_plan_promises() -> None:
    times = {name: value.default for name, value in inspect.signature(Keys).parameters.items()}
    del times["url"]
    assert times == {"pause": 30, "limit": 5, "refresh": 120, "keep": 300}


@pytest.mark.parametrize("answer", [b"", b"<p>", b"[]", b"{}", b'{"keys": 7}', b'{"keys": [7]}'])
async def test_a_strange_answer_gives_no_keys(key_server: KeyServer, answer: bytes) -> None:
    key_server.answer = answer
    assert await keys_from(key_server).find("test") is None
