"""Unit checks for the worker's event-loop lifecycle (no real queue)."""

import asyncio
import os

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")
os.environ.setdefault("DATABASE_URL_SYNC", "postgresql+psycopg://test:test@localhost/test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("CELERY_BROKER_URL", "redis://localhost:6379/1")
os.environ.setdefault("CELERY_RESULT_BACKEND", "redis://localhost:6379/2")
os.environ.setdefault("JWT_SECRET", "test-only-value-at-least-24-characters")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "local-test-secret")

from app.worker import run_async


def test_worker_reuses_event_loop():
    async def identity():
        return asyncio.get_running_loop()

    assert run_async(identity()) is run_async(identity())
