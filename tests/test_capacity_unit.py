"""Fast unit checks; the database and queue are mocked, not integration-tested."""

import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

# Imports construct an engine, but these tests never connect to it.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")
os.environ.setdefault("DATABASE_URL_SYNC", "postgresql+psycopg://test:test@localhost/test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("CELERY_BROKER_URL", "redis://localhost:6379/1")
os.environ.setdefault("CELERY_RESULT_BACKEND", "redis://localhost:6379/2")
os.environ.setdefault("JWT_SECRET", "test-only-value-at-least-24-characters")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "local-test-secret")

from app.models import OrderStatus, Role
from app.services import update_order_status


class FakeSession:
    def __init__(self, order, rider):
        self.values = iter([order, rider])

    @asynccontextmanager
    async def begin(self):
        yield

    async def scalar(self, query):
        return next(self.values)

    async def refresh(self, value):
        pass


@pytest.mark.asyncio
async def test_delivered_releases_capacity_once(monkeypatch):
    monkeypatch.setattr("app.services.publish_order", AsyncMock())
    order = SimpleNamespace(
        id="order", status=OrderStatus.PICKED_UP, rider_id="rider",
        customer_id="customer", restaurant_id="restaurant", total=10,
    )
    rider = SimpleNamespace(id="rider", role=Role.RIDER, active_load=2)
    await update_order_status(FakeSession(order, rider), order.id, rider, OrderStatus.DELIVERED)
    assert order.status == OrderStatus.DELIVERED
    assert rider.active_load == 1
    with pytest.raises(HTTPException) as error:
        await update_order_status(FakeSession(order, rider), order.id, rider, OrderStatus.DELIVERED)
    assert error.value.status_code == 409
    assert rider.active_load == 1
