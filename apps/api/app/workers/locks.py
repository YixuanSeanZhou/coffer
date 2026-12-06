"""Redis distributed sync locks with sync_dirty coalescing and per-institution rate limiting."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

SYNC_LOCK_KEY_PREFIX = "sync_lock:"
SYNC_DIRTY_KEY_PREFIX = "sync_dirty:"
RATE_LIMIT_KEY_PREFIX = "rate_limit:institution:"

# Atomically verify owner, delete lock, and atomically pop dirty flag.
# Returns: 1 if lock released & dirty was set; 0 if lock released & not dirty; -1 if not owner.
_RELEASE_AND_CHECK_DIRTY_LUA = """
local current_owner = redis.call("GET", KEYS[1])
if current_owner == ARGV[1] then
    redis.call("DEL", KEYS[1])
    local dirty = redis.call("GET", KEYS[2])
    if dirty then
        redis.call("DEL", KEYS[2])
        return 1
    end
    return 0
end
return -1
"""

# Atomically renew lock TTL only if still owned by caller.
_RENEW_LOCK_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("EXPIRE", KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

# Sliding-window rate limiter using a Redis sorted set.
# KEYS[1]: bucket key
# ARGV[1]: now (float seconds)
# ARGV[2]: window_seconds (float)
# ARGV[3]: max_requests (int)
# ARGV[4]: unique member id
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local max_requests = tonumber(ARGV[3])
local member = ARGV[4]

redis.call("ZREMRANGEBYSCORE", key, "-inf", now - window)
local count = redis.call("ZCARD", key)
if count < max_requests then
    redis.call("ZADD", key, now, member)
    redis.call("EXPIRE", key, math.ceil(window) + 1)
    return 1
end
return 0
"""


class SyncLockManager:
    """Distributed per-connection sync lock with sync_dirty coalescing."""

    def __init__(
        self,
        redis_client: Any,
        *,
        lock_ttl: int = 300,
        dirty_ttl: int = 600,
    ) -> None:
        self.redis = redis_client
        self.lock_ttl = lock_ttl
        self.dirty_ttl = dirty_ttl

    @staticmethod
    def lock_key(connection_id: uuid.UUID | str) -> str:
        return f"{SYNC_LOCK_KEY_PREFIX}{connection_id}"

    @staticmethod
    def dirty_key(connection_id: uuid.UUID | str) -> str:
        return f"{SYNC_DIRTY_KEY_PREFIX}{connection_id}"

    async def acquire_or_mark_dirty(
        self,
        connection_id: uuid.UUID | str,
    ) -> str | None:
        """Acquire sync_lock:{id} NX EX 300, or set sync_dirty:{id} EX 600 if already held."""
        owner = str(uuid.uuid4())
        acquired = await self.redis.set(
            self.lock_key(connection_id),
            owner,
            nx=True,
            ex=self.lock_ttl,
        )
        if acquired:
            return owner

        # Lock is currently held by another worker -> coalesce without dropping webhook
        await self.redis.set(
            self.dirty_key(connection_id),
            "1",
            ex=self.dirty_ttl,
        )
        return None

    async def renew_lock(
        self,
        connection_id: uuid.UUID | str,
        owner: str,
    ) -> bool:
        """Extend the lock TTL if still owned by this worker."""
        lkey = self.lock_key(connection_id)
        if hasattr(self.redis, "eval"):
            res = await self.redis.eval(
                _RENEW_LOCK_LUA,
                1,
                lkey,
                owner,
                str(self.lock_ttl),
            )
            return int(res) == 1

        current = await self.redis.get(lkey)
        if isinstance(current, bytes):
            current = current.decode("utf-8")
        if current == owner:
            await self.redis.expire(lkey, self.lock_ttl)
            return True
        return False

    async def release_and_check_dirty(
        self,
        connection_id: uuid.UUID | str,
        owner: str,
    ) -> bool:
        """Atomically verify owner, delete lock, and consume sync_dirty flag.

        Returns True iff the lock belonged to `owner` AND `sync_dirty:{id}` was set,
        signaling that one follow-up DELTA_SYNC job should be enqueued.
        """
        lkey = self.lock_key(connection_id)
        dkey = self.dirty_key(connection_id)
        if hasattr(self.redis, "eval"):
            result = await self.redis.eval(
                _RELEASE_AND_CHECK_DIRTY_LUA,
                2,
                lkey,
                dkey,
                owner,
            )
            return int(result) == 1

        # Non-Lua fallback for minimal in-memory test stubs
        current = await self.redis.get(lkey)
        if isinstance(current, bytes):
            current = current.decode("utf-8")
        if current != owner:
            return False

        await self.redis.delete(lkey)
        dirty = await self.redis.get(dkey)
        if dirty:
            await self.redis.delete(dkey)
            return True
        return False


class InstitutionRateLimiter:
    """Lightweight Redis sliding-window token bucket rate limiter per institution_id."""

    def __init__(
        self,
        redis_client: Any,
        *,
        max_requests: int = 30,
        window_seconds: float = 60.0,
    ) -> None:
        self.redis = redis_client
        self.max_requests = max_requests
        self.window_seconds = window_seconds

    @staticmethod
    def bucket_key(institution_id: str) -> str:
        return f"{RATE_LIMIT_KEY_PREFIX}{institution_id}"

    async def acquire(self, institution_id: str) -> bool:
        """Attempt to consume 1 token from the institution's sliding window."""
        now = time.time()
        member = f"{now:.6f}:{uuid.uuid4().hex}"
        key = self.bucket_key(institution_id)

        if hasattr(self.redis, "eval"):
            allowed = await self.redis.eval(
                _SLIDING_WINDOW_LUA,
                1,
                key,
                str(now),
                str(self.window_seconds),
                str(self.max_requests),
                member,
            )
            return int(allowed) == 1

        # Fallback using individual sorted-set commands
        await self.redis.zremrangebyscore(key, "-inf", now - self.window_seconds)
        count = await self.redis.zcard(key)
        if int(count) < self.max_requests:
            await self.redis.zadd(key, {member: now})
            await self.redis.expire(key, int(self.window_seconds) + 1)
            return True
        return False

    async def wait_and_acquire(
        self,
        institution_id: str,
        *,
        max_wait_seconds: float = 10.0,
        poll_interval: float = 0.25,
    ) -> bool:
        """Poll until a token is acquired or max_wait_seconds elapses."""
        deadline = time.monotonic() + max_wait_seconds
        while True:
            if await self.acquire(institution_id):
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(poll_interval)
