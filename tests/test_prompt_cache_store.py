"""RedisPromptCacheStore against the real Redis (needs `make up`).

Uses Redis database 15 and a key namespace unique to each test, and removes its keys, so the
developer's own cache entries are never touched. TTLs are milliseconds, not minutes.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from tokensaver.prompting import RedisPromptCacheStore
from tokensaver.prompting.cache import COUNT_TTL_MS
from tokensaver.settings import get_settings

pytestmark = pytest.mark.db


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    url = get_settings().redis_url.rsplit("/", 1)[0] + "/15"
    client = Redis.from_url(url)
    try:
        await client.ping()
    except RedisConnectionError:
        await client.aclose()
        pytest.fail("Redis not reachable: run `make up`", pytrace=False)
    yield client
    await client.aclose()


@pytest.fixture
async def key(redis: Redis) -> AsyncIterator[str]:
    name = f"tokensaver-test:{uuid.uuid4()}"
    yield name
    await redis.delete(name)


async def test_a_lookup_before_any_mark_misses_and_stores_nothing(
    redis: Redis, key: str
) -> None:
    store = RedisPromptCacheStore(redis)

    assert await store.lookup(key, 60_000) is False
    assert await redis.exists(key) == 0


async def test_a_marked_entry_is_read_and_its_lifetime_restarts(
    redis: Redis, key: str
) -> None:
    store = RedisPromptCacheStore(redis)
    await store.mark(key, 200)

    assert await store.lookup(key, 60_000) is True
    assert await redis.pttl(key) > 59_000  # restarted at the lookup's TTL


async def test_an_entry_expires_after_its_ttl(redis: Redis, key: str) -> None:
    store = RedisPromptCacheStore(redis)
    await store.mark(key, 50)

    await asyncio.sleep(0.1)

    assert await store.lookup(key, 60_000) is False


async def test_mark_keeps_an_entry_that_a_read_already_refreshed(
    redis: Redis, key: str
) -> None:
    store = RedisPromptCacheStore(redis)
    await store.mark(key, 60_000)
    await store.lookup(key, 120_000)

    await store.mark(key, 1_000)  # a slower writer marking late

    assert await redis.pttl(key) > 100_000


async def test_prefix_counts_are_stored_with_a_seven_day_expiry(
    redis: Redis, key: str
) -> None:
    store = RedisPromptCacheStore(redis)

    assert await store.get_count(key) is None
    await store.set_count(key, 617)
    await redis.pexpire(key, 1_000)  # as if it had nearly expired

    assert await store.get_count(key) == 617
    assert await redis.pttl(key) > COUNT_TTL_MS - 60_000  # use refreshed the expiry
