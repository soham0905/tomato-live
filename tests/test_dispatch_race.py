"""Black-box integration coverage for the dispatch invariants.

Run against the Compose stack with:
  $env:TOMATO_TEST_BASE_URL='http://localhost:8001'; pytest -m integration
"""

import hashlib
import hmac
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest


BASE_URL = os.getenv("TOMATO_TEST_BASE_URL")
pytestmark = pytest.mark.integration


def signature(secret: str, body: bytes) -> str:
    timestamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


@pytest.fixture
def client():
    if not BASE_URL:
        pytest.skip("Set TOMATO_TEST_BASE_URL to run integration tests")
    with httpx.Client(base_url=BASE_URL, timeout=20) as value:
        yield value


def ready_order(client: httpx.Client, customer: dict, restaurant: dict, secret: str) -> dict:
    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {customer['token']}", "Idempotency-Key": str(uuid.uuid4())},
        json={
            "restaurant_id": restaurant["id"],
            "dropoff_lat": 19.08,
            "dropoff_lng": 72.88,
            "items": [{"name": "Race test", "quantity": 1, "unit_price": "100.00"}],
        },
    )
    order.raise_for_status()
    created = order.json()
    body = ('{"id":"%s","type":"payment.succeeded","data":{"order_id":"%s","amount":"100.00"}}' % (uuid.uuid4(), created["id"])).encode()
    payment = client.post(
        "/api/payments/webhook",
        headers={"X-Signature": signature(secret, body), "Content-Type": "application/json"},
        content=body,
    )
    payment.raise_for_status()
    response = client.post(
        f"/api/orders/{created['id']}/status",
        headers={"Authorization": f"Bearer {restaurant['token']}"},
        json={"status": "READY"},
    )
    response.raise_for_status()
    return created


def wait_for_offers(client: httpx.Client, rider: dict, expected: int) -> list[dict]:
    headers = {"Authorization": f"Bearer {rider['token']}"}
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(f"/api/riders/{rider['id']}/offers", headers=headers)
        response.raise_for_status()
        offers = response.json()["offers"]
        if len(offers) == expected:
            return offers
        time.sleep(0.2)
    pytest.fail(f"Expected {expected} active offers before dispatch deadline")


def test_concurrent_offer_accept_is_single_assignment_and_enforces_capacity(client: httpx.Client):
    secret = os.getenv("TOMATO_TEST_WEBHOOK_SECRET", "local-webhook-secret")
    actors = client.post(
        "/api/eval/actors",
        json={"riders": 1, "restaurants": 1, "customers": 2, "near": {"lat": 19.076, "lng": 72.8777}, "rider_capacity": 1},
    )
    actors.raise_for_status()
    actors = actors.json()
    rider, restaurant = actors["riders"][0], actors["restaurants"][0]
    location = client.post(
        f"/api/riders/{rider['id']}/location",
        headers={"Authorization": f"Bearer {rider['token']}"},
        json={"lat": 19.076, "lng": 72.8777},
    )
    location.raise_for_status()
    first = ready_order(client, actors["customers"][0], restaurant, secret)
    offer_id = wait_for_offers(client, rider, 1)[0]["offer_id"]

    def accept():
        return client.post(
            f"/api/riders/{rider['id']}/offers/{offer_id}/accept",
            headers={"Authorization": f"Bearer {rider['token']}"},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(lambda _: accept(), range(2)))
    assert sorted(statuses) == [200, 409]
    assigned = client.get(f"/api/orders/{first['id']}", headers={"Authorization": f"Bearer {rider['token']}"}).json()
    assert assigned["rider_id"] == rider["id"]

    ready_order(client, actors["customers"][1], restaurant, secret)
    time.sleep(1)  # Allow the asynchronous dispatcher to observe active_load=capacity.
    capacity_offers = client.get(f"/api/riders/{rider['id']}/offers", headers={"Authorization": f"Bearer {rider['token']}"}).json()
    assert capacity_offers["offers"] == []
