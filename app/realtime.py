"""Redis is used for the high-write location path and SSE fan-out."""

import json

import redis.asyncio as redis

from app.config import settings


_redis: redis.Redis | None = None


def redis_client() -> redis.Redis:
    global _redis
    if _redis is None:
        _redis = redis.from_url(settings().redis_url, decode_responses=True)
    return _redis


async def publish_order(order_id: str, event: dict) -> None:
    await redis_client().publish(f"tomato:order:{order_id}", json.dumps(event, default=str))


async def rider_location(rider_id: str) -> tuple[float | None, float | None, bool]:
    client = redis_client()
    position = await client.geopos("tomato:active-riders", rider_id)
    online = bool(await client.exists(f"tomato:rider:{rider_id}:online"))
    if not position or position[0] is None:
        return None, None, online
    longitude, latitude = position[0]
    return float(latitude), float(longitude), online

