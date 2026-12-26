"""Exercise the evaluator contract with moving riders and payment-gated orders.

Run only against an environment where ENABLE_EVAL_ENDPOINTS=true.  This is a load
smoke test, not a replacement for provider-level load testing.
"""

import argparse
import asyncio
import hashlib
import hmac
import json
import time
import uuid

import httpx


async def request(client: httpx.AsyncClient, method: str, path: str, **kwargs):
    response = await client.request(method, path, **kwargs)
    response.raise_for_status()
    return response.json()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def payment_signature(secret: str, body: bytes) -> str:
    timestamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


async def make_ready_order(
    client: httpx.AsyncClient, customer: dict, restaurant: dict, secret: str, index: int
) -> str:
    order = await request(
        client,
        "POST",
        "/api/orders",
        headers={**bearer(customer["token"]), "Idempotency-Key": str(uuid.uuid4())},
        json={
            "restaurant_id": restaurant["id"],
            "dropoff_lat": 19.076 + (index % 10) * 0.0002,
            "dropoff_lng": 72.8777 + (index % 10) * 0.0002,
            "items": [{"name": "Simulator meal", "quantity": 1, "unit_price": "199.00"}],
        },
    )
    event = {
        "id": f"sim-{uuid.uuid4()}",
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": "199.00"},
    }
    body = json.dumps(event, separators=(",", ":")).encode()
    await request(
        client,
        "POST",
        "/api/payments/webhook",
        headers={"X-Signature": payment_signature(secret, body)},
        content=body,
    )
    await request(
        client,
        "POST",
        f"/api/orders/{order['id']}/status",
        headers=bearer(restaurant["token"]),
        json={"status": "READY"},
    )
    return order["id"]


async def accept_available_offers(client: httpx.AsyncClient, rider: dict) -> int:
    offers = await request(client, "GET", f"/api/riders/{rider['id']}/offers", headers=bearer(rider["token"]))
    accepted = 0
    for offer in offers["offers"]:
        response = await client.post(
            f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept", headers=bearer(rider["token"])
        )
        if response.status_code == 200:
            accepted += 1
    return accepted


async def run(args: argparse.Namespace) -> None:
    limits = httpx.Limits(max_connections=250, max_keepalive_connections=100)
    async with httpx.AsyncClient(base_url=args.base_url.rstrip("/"), timeout=30, limits=limits) as client:
        actors = await request(
            client,
            "POST",
            "/api/eval/actors",
            json={
                "riders": args.riders,
                "restaurants": 1,
                "customers": args.orders,
                "near": {"lat": 19.076, "lng": 72.8777},
                "rider_capacity": args.rider_capacity,
            },
        )
        await asyncio.gather(
            *(
                request(
                    client,
                    "POST",
                    f"/api/riders/{rider['id']}/location",
                    headers=bearer(rider["token"]),
                    json={"lat": 19.076 + (i % 20) * 0.0001, "lng": 72.8777, "speed_kmh": 18},
                )
                for i, rider in enumerate(actors["riders"])
            )
        )
        orders = await asyncio.gather(
            *(
                make_ready_order(client, customer, actors["restaurants"][0], args.webhook_secret, index)
                for index, customer in enumerate(actors["customers"])
            )
        )
        accepted = 0
        deadline = time.monotonic() + args.wait_seconds
        while time.monotonic() < deadline and accepted < len(orders):
            accepted += sum(await asyncio.gather(*(accept_available_offers(client, rider) for rider in actors["riders"])))
            await asyncio.sleep(1)
        print(json.dumps({"orders_created": len(orders), "orders_assigned": accepted, "riders": args.riders}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8001")
    parser.add_argument("--webhook-secret", default="local-webhook-secret")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--rider-capacity", type=int, default=2)
    parser.add_argument("--wait-seconds", type=int, default=90)
    asyncio.run(run(parser.parse_args()))
