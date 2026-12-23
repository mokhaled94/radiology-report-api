"""Sliding-window rate limit. The Lua script makes check-and-count one atomic step."""

import time
import uuid

from redis.asyncio import Redis

_SCRIPT = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, ARGV[1] - ARGV[2])
local used = redis.call('ZCARD', KEYS[1])
if used < tonumber(ARGV[3]) then
  redis.call('ZADD', KEYS[1], ARGV[1], ARGV[4])
  redis.call('PEXPIRE', KEYS[1], ARGV[2])
  return {1, tonumber(ARGV[3]) - used - 1, 0}
end
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
return {0, 0, oldest[2] + ARGV[2] - ARGV[1]}
"""


async def check(redis: Redis, key: str, limit: int, window_seconds: int) -> tuple[bool, int, int]:
    """Return (allowed, requests left, seconds until one frees up)."""
    now = int(time.time() * 1000)
    allowed, left, wait_ms = await redis.eval(
        _SCRIPT, 1, f"rate:{key}", now, window_seconds * 1000, limit, uuid.uuid4().hex
    )
    return bool(allowed), int(left), max(1, -(-int(wait_ms) // 1000)) if not allowed else 0
