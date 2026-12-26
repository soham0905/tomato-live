"""Domain operations. HTTP handlers delegate durable state changes here."""

import hashlib
import hmac
import json
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Actor, DispatchOffer, OfferStatus, Order, OrderStatus, PaymentEvent, Role
from app.realtime import publish_order, redis_client, rider_location


def order_payload(order: Order) -> dict:
    return {
        "id": order.id,
        "status": order.status,
        "total": order.total,
        "restaurant_id": order.restaurant_id,
        "customer_id": order.customer_id,
        "rider_id": order.rider_id,
    }


def visible_to(order: Order, actor: Actor) -> bool:
    return actor.role == Role.ADMIN or actor.id in {
        order.customer_id,
        order.restaurant_id,
        order.rider_id,
    }


async def read_order_for_actor(session: AsyncSession, order_id: str, actor: Actor) -> Order:
    order = await session.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if not visible_to(order, actor):
        raise HTTPException(status_code=403, detail="Order is not visible to this actor")
    return order


async def create_order(
    session: AsyncSession,
    customer: Actor,
    restaurant_id: str,
    idempotency_key: str,
    dropoff_lat: float,
    dropoff_lng: float,
    items: list[dict],
) -> tuple[Order, bool]:
    if len(idempotency_key) > 128:
        raise HTTPException(status_code=400, detail="Idempotency-Key may contain at most 128 characters")
    async with session.begin():
        restaurant = await session.get(Actor, restaurant_id)
        if restaurant is None or restaurant.role != Role.RESTAURANT:
            raise HTTPException(status_code=422, detail="restaurant_id must identify a restaurant")
        if restaurant.latitude is None or restaurant.longitude is None:
            raise HTTPException(status_code=422, detail="Restaurant does not have a dispatch location")
        previous = await session.scalar(
            select(Order).where(
                Order.customer_id == customer.id, Order.idempotency_key == idempotency_key
            )
        )
        if previous is not None:
            return previous, True
        total = sum((Decimal(str(row["unit_price"])) * row["quantity"] for row in items), Decimal("0"))
        order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            idempotency_key=idempotency_key,
            total=total,
            items={"items": items},
            pickup_latitude=restaurant.latitude,
            pickup_longitude=restaurant.longitude,
            dropoff_latitude=dropoff_lat,
            dropoff_longitude=dropoff_lng,
        )
        session.add(order)
    await session.refresh(order)
    return order, False


async def update_order_status(
    session: AsyncSession, order_id: str, actor: Actor, requested: str
) -> Order:
    async with session.begin():
        order = await session.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        allowed = False
        if requested == OrderStatus.READY:
            allowed = actor.role == Role.RESTAURANT and actor.id == order.restaurant_id
            valid_from = {OrderStatus.ACCEPTED}
        elif requested in {OrderStatus.PICKED_UP, OrderStatus.DELIVERED}:
            allowed = actor.role == Role.RIDER and actor.id == order.rider_id
            valid_from = {
                OrderStatus.READY if requested == OrderStatus.PICKED_UP else OrderStatus.PICKED_UP
            }
        elif requested == OrderStatus.CANCELLED:
            allowed = actor.role == Role.ADMIN or actor.id in {order.customer_id, order.restaurant_id}
            valid_from = {OrderStatus.PLACED, OrderStatus.ACCEPTED}
        else:
            valid_from = set()
        if not allowed:
            raise HTTPException(status_code=403, detail="Actor cannot make this transition")
        if order.status not in valid_from:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot transition order from {order.status} to {requested}",
            )
        order.status = requested
        if requested in {OrderStatus.DELIVERED, OrderStatus.CANCELLED} and order.rider_id:
            # Release the occupied slot exactly once, inside the same transaction as
            # the terminal transition. Repeated transitions are rejected above.
            rider = await session.scalar(select(Actor).where(Actor.id == order.rider_id).with_for_update())
            if rider is not None and rider.active_load > 0:
                rider.active_load -= 1
    await session.refresh(order)
    await publish_order(order.id, {"type": "status", **order_payload(order)})
    return order


async def process_payment(
    session: AsyncSession, event_id: str, order_id: str, amount: Decimal, raw_body: bytes
) -> tuple[Order, bool]:
    async with session.begin():
        recorded = await session.get(PaymentEvent, event_id)
        order = await session.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None:
            raise HTTPException(status_code=404, detail="Payment references an unknown order")
        if recorded is not None:
            return order, True
        if amount != order.total:
            raise HTTPException(status_code=422, detail="Payment amount does not match order total")
        if order.status == OrderStatus.PLACED:
            order.status = OrderStatus.ACCEPTED
        elif order.status != OrderStatus.ACCEPTED:
            raise HTTPException(status_code=409, detail="Payment cannot be applied in the current state")
        session.add(PaymentEvent(id=event_id, order_id=order.id, payload=raw_body.decode("utf-8")))
    await session.refresh(order)
    await publish_order(order.id, {"type": "payment.accepted", **order_payload(order)})
    return order, False


def valid_signature(header: str | None, raw_body: bytes) -> bool:
    if not header:
        return False
    fragments = dict(fragment.split("=", 1) for fragment in header.split(",") if "=" in fragment)
    timestamp = fragments.get("t")
    signature = fragments.get("v1")
    if timestamp is None or signature is None:
        return False
    try:
        if abs(datetime.now(UTC).timestamp() - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    expected = hmac.new(
        settings().payment_webhook_secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


async def record_location(
    session: AsyncSession, rider: Actor, latitude: float, longitude: float
) -> tuple[float, float, bool]:
    client = redis_client()
    await client.geoadd("tomato:active-riders", [longitude, latitude, rider.id])
    await client.setex(f"tomato:rider:{rider.id}:online", settings().location_ttl_seconds, "1")
    active_orders = await session.scalars(
        select(Order).where(
            Order.rider_id == rider.id,
            Order.status.in_([OrderStatus.READY, OrderStatus.PICKED_UP]),
        )
    )
    for order in active_orders:
        await publish_order(
            order.id,
            {
                "type": "rider.location",
                "order_id": order.id,
                "status": order.status,
                "rider_id": rider.id,
                "rider_location": {"lat": latitude, "lng": longitude},
                "eta_seconds": eta_seconds(order, latitude, longitude),
            },
        )
    return latitude, longitude, True


async def create_dispatch_offer(order_id: str) -> str | None:
    """Create one nearest-rider offer. Called only from a Celery task."""
    from app.db import Session

    client = redis_client()
    async with Session() as session:
        async with session.begin():
            order = await session.scalar(select(Order).where(Order.id == order_id).with_for_update())
            if order is None or order.status != OrderStatus.READY or order.rider_id is not None:
                return None
            existing = await session.scalar(
                select(DispatchOffer).where(
                    DispatchOffer.order_id == order.id, DispatchOffer.status == OfferStatus.PENDING
                )
            )
            if existing is not None:
                return existing.id
            # A timeout must advance through the candidate list instead of repeatedly
            # offering the same order to the same rider.  Previous offers remain the
            # durable audit trail for that decision.
            already_offered = set(
                await session.scalars(
                    select(DispatchOffer.rider_id).where(DispatchOffer.order_id == order.id)
                )
            )
            # Search the entire configured radius in distance order. A closer
            # offline, full, or previously offered rider must not hide a farther
            # available rider.
            candidates = await client.geosearch(
                "tomato:active-riders",
                longitude=order.pickup_longitude,
                latitude=order.pickup_latitude,
                radius=20,
                unit="km",
                sort="ASC",
            )
            for rider_id in dict.fromkeys(str(candidate) for candidate in candidates):
                if rider_id in already_offered:
                    continue
                online = await client.exists(f"tomato:rider:{rider_id}:online")
                if not online:
                    continue
                rider = await session.scalar(
                    select(Actor).where(Actor.id == rider_id).with_for_update(skip_locked=True)
                )
                if rider is None or rider.role != Role.RIDER:
                    continue
                # The row lock serializes simultaneous dispatchers selecting the
                # same rider; pending offers reserve slots as well as active orders.
                pending_count = await session.scalar(
                    select(func.count()).select_from(DispatchOffer).where(
                        DispatchOffer.rider_id == rider.id,
                        DispatchOffer.status == OfferStatus.PENDING,
                        DispatchOffer.expires_at > datetime.now(UTC),
                    )
                )
                if rider.active_load + pending_count >= rider.capacity:
                    continue
                offer = DispatchOffer(
                    order_id=order.id,
                    rider_id=rider.id,
                    expires_at=datetime.now(UTC) + timedelta(seconds=settings().offer_ttl_seconds),
                )
                session.add(offer)
                await session.flush()
                offer_id = offer.id
                break
            else:
                # Capacity or presence can change after this dispatch attempt.
                # Retry asynchronously; each attempt rechecks durable order state.
                from app.worker import celery_app

                celery_app.send_task("tomato.dispatch_order", [order_id], countdown=5)
                return None
    await publish_order(order_id, {"type": "dispatch.offer_created", "offer_id": offer_id})
    from app.worker import celery_app

    celery_app.send_task("tomato.expire_offer", [offer_id], countdown=settings().offer_ttl_seconds + 1)
    return offer_id


async def accept_offer(session: AsyncSession, rider: Actor, offer_id: str) -> Order:
    async with session.begin():
        offer = await session.scalar(select(DispatchOffer).where(DispatchOffer.id == offer_id).with_for_update())
        if offer is None or offer.rider_id != rider.id:
            raise HTTPException(status_code=404, detail="Offer not found")
        order = await session.scalar(select(Order).where(Order.id == offer.order_id).with_for_update())
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        if offer.status != OfferStatus.PENDING or offer.expires_at <= datetime.now(UTC):
            offer.status = OfferStatus.EXPIRED
            raise HTTPException(status_code=409, detail="Offer has expired")
        if order.rider_id is not None or order.status != OrderStatus.READY:
            offer.status = OfferStatus.EXPIRED
            raise HTTPException(status_code=409, detail="Order is no longer available")
        locked_rider = await session.scalar(select(Actor).where(Actor.id == rider.id).with_for_update())
        if locked_rider is None or locked_rider.active_load >= locked_rider.capacity:
            raise HTTPException(status_code=409, detail="Rider is at capacity")
        order.rider_id = rider.id
        locked_rider.active_load += 1
        offer.status = OfferStatus.ACCEPTED
        await session.execute(
            update(DispatchOffer)
            .where(
                DispatchOffer.order_id == order.id,
                DispatchOffer.id != offer.id,
                DispatchOffer.status == OfferStatus.PENDING,
            )
            .values(status=OfferStatus.EXPIRED)
        )
    await session.refresh(order)
    await publish_order(order.id, {"type": "rider.assigned", **order_payload(order)})
    return order


async def decline_offer(session: AsyncSession, rider: Actor, offer_id: str) -> str:
    async with session.begin():
        offer = await session.scalar(select(DispatchOffer).where(DispatchOffer.id == offer_id).with_for_update())
        if offer is None or offer.rider_id != rider.id:
            raise HTTPException(status_code=404, detail="Offer not found")
        if offer.status != OfferStatus.PENDING:
            raise HTTPException(status_code=409, detail="Offer is no longer pending")
        offer.status = OfferStatus.DECLINED
        order_id = offer.order_id
    from app.worker import celery_app

    celery_app.send_task("tomato.dispatch_order", [order_id])
    return order_id


async def expire_offer(offer_id: str) -> None:
    from app.db import Session

    async with Session() as session:
        async with session.begin():
            offer = await session.scalar(select(DispatchOffer).where(DispatchOffer.id == offer_id).with_for_update())
            if offer is None or offer.status != OfferStatus.PENDING:
                return
            offer.status = OfferStatus.EXPIRED
            order_id = offer.order_id
    await create_dispatch_offer(order_id)


def eta_seconds(order: Order, rider_lat: float, rider_lng: float) -> int:
    distance_km = haversine_km(rider_lat, rider_lng, order.dropoff_latitude, order.dropoff_longitude)
    return max(60, int(distance_km / 22 * 3600))


def haversine_km(a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> float:
    radius = 6371.0
    d_lat = math.radians(b_lat - a_lat)
    d_lng = math.radians(b_lng - a_lng)
    value = math.sin(d_lat / 2) ** 2 + math.cos(math.radians(a_lat)) * math.cos(
        math.radians(b_lat)
    ) * math.sin(d_lng / 2) ** 2
    return radius * 2 * math.asin(math.sqrt(value))


async def tracking_snapshot(order: Order) -> dict:
    payload = {"type": "snapshot", **order_payload(order)}
    if order.rider_id:
        latitude, longitude, online = await rider_location(order.rider_id)
        payload["rider_location"] = (
            {"lat": latitude, "lng": longitude} if latitude is not None and longitude is not None else None
        )
        payload["rider_online"] = online
        if latitude is not None and longitude is not None:
            payload["eta_seconds"] = eta_seconds(order, latitude, longitude)
    return payload


async def grounded_support(session: AsyncSession, order: Order) -> tuple[str, str]:
    if order.status == OrderStatus.DELIVERED:
        return "Your order has been delivered.", "none"
    if order.status == OrderStatus.PICKED_UP:
        return "Your rider has collected the order and is travelling to the drop-off location.", "rider_en_route"
    if order.status == OrderStatus.READY and order.rider_id is None:
        return "The restaurant has marked the order ready; dispatch is looking for an available rider.", "awaiting_rider"
    if order.status == OrderStatus.READY:
        return "A rider has been assigned and will collect the ready order next.", "awaiting_pickup"
    if order.status == OrderStatus.ACCEPTED:
        return "Payment is confirmed. The restaurant is preparing your order.", "restaurant_preparing"
    if order.status == OrderStatus.PLACED:
        return "Your order is awaiting payment confirmation.", "awaiting_payment"
    return "This order was cancelled before delivery.", "cancelled"

