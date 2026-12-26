"""Dispatch candidate selection with fake persistence, not an integration test."""

import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")
os.environ.setdefault("DATABASE_URL_SYNC", "postgresql+psycopg://test:test@localhost/test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("CELERY_BROKER_URL", "redis://localhost:6379/1")
os.environ.setdefault("CELERY_RESULT_BACKEND", "redis://localhost:6379/2")
os.environ.setdefault("JWT_SECRET", "test-only-value-at-least-24-characters")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "local-test-secret")

from app.models import OrderStatus, Role
from app.services import create_dispatch_offer


class SessionFake:
    def __init__(self, values):
        self.values = iter(values)
        self.added = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    @asynccontextmanager
    async def begin(self):
        yield

    async def scalar(self, _query):
        return next(self.values)

    async def scalars(self, _query):
        return []

    def add(self, value):
        self.added.append(value)

    async def flush(self):
        self.added[-1].id = "offer-test"


@pytest.mark.asyncio
async def test_dispatch_skips_rider_whose_pending_offers_fill_capacity(monkeypatch):
    order = SimpleNamespace(id="order", status=OrderStatus.READY, rider_id=None,
                            pickup_latitude=19.08, pickup_longitude=72.88,
                            dispatch_attempts=0)
    first = SimpleNamespace(id="near", role=Role.RIDER, active_load=1, capacity=2)
    second = SimpleNamespace(id="far", role=Role.RIDER, active_load=0, capacity=2)
    session = SessionFake([order, None, first, 1, second, 0])
    client = SimpleNamespace(geosearch=AsyncMock(return_value=["near", "far"]),
                             exists=AsyncMock(return_value=1))
    send_task = Mock()
    monkeypatch.setattr("app.db.Session", lambda: session)
    monkeypatch.setattr("app.services.redis_client", lambda: client)
    monkeypatch.setattr("app.services.publish_order", AsyncMock())
    monkeypatch.setattr("app.worker.celery_app.send_task", send_task)

    offer_id = await create_dispatch_offer("order")
    assert offer_id
    assert session.added[0].rider_id == "far"
    assert client.geosearch.await_args.kwargs["radius"] == 20
    send_task.assert_called_once_with("tomato.expire_offer", [offer_id], countdown=31)
