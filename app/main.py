"""Tomato Live's HTTP boundary: validation in, durable domain operations out."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, AsyncIterator
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import db_session, initialise_database
from app.deps import current_actor, require_role
from app.models import Actor, DispatchOffer, OfferStatus, OrderStatus, Role
from app.realtime import publish_order, redis_client
from app.schemas import (
    ActorProfile,
    AuthResponse,
    CreateOrderRequest,
    EvalActor,
    EvalActorsRequest,
    EvalActorsResponse,
    LoginRequest,
    OfferResponse,
    OrderResponse,
    PaymentWebhook,
    RegisterRequest,
    RiderLocationRequest,
    RiderLocationResponse,
    RiderOffersResponse,
    StatusUpdateRequest,
    SupportAskRequest,
    SupportAskResponse,
)
from app.security import hash_password, issue_token, verify_password
from app.services import (
    accept_offer,
    create_order,
    decline_offer,
    grounded_support,
    order_payload,
    process_payment,
    read_order_for_actor,
    record_location,
    tracking_snapshot,
    update_order_status,
    valid_signature,
)
from app.worker import celery_app


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await initialise_database()
    await redis_client().ping()
    yield


app = FastAPI(
    title="Tomato Live",
    version="1.0.0",
    description="Queue-driven food-order dispatch, rider tracking, and grounded customer support.",
    lifespan=lifespan,
)


def api_error(status_code: int, code: str, message: str, details: object | None = None) -> JSONResponse:
    body: dict[str, object] = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(status_code=status_code, content=body)


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
    return api_error(exc.status_code, "request_rejected", str(exc.detail))


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    return api_error(422, "validation_error", "Request data is invalid", exc.errors())


@app.middleware("http")
async def fixed_window_rate_limit(request: Request, call_next):
    if request.url.path in {"/health", "/ready", "/docs", "/openapi.json"}:
        return await call_next(request)
    key = f"tomato:rate:{request.client.host if request.client else 'unknown'}"
    try:
        count = await redis_client().incr(key)
        if count == 1:
            await redis_client().expire(key, 60)
        if count > settings().rate_limit_per_minute:
            return api_error(429, "rate_limited", "Too many requests; retry in a minute")
    except Exception:
        # Redis is a performance dependency here; it must not make an order API unavailable.
        pass
    return await call_next(request)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
async def ready(session: AsyncSession = Depends(db_session)) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    await redis_client().ping()
    return {"status": "ready"}


@app.post("/api/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, session: AsyncSession = Depends(db_session)) -> AuthResponse:
    if payload.role in {Role.RESTAURANT, Role.RIDER} and payload.location is None:
        raise HTTPException(status_code=422, detail="Restaurants and riders require a location")
    async with session.begin():
        already_exists = await session.scalar(select(Actor).where(Actor.email == str(payload.email).lower()))
        if already_exists is not None:
            raise HTTPException(status_code=409, detail="An account with this email already exists")
        actor = Actor(
            email=str(payload.email).lower(),
            password_hash=hash_password(payload.password),
            role=payload.role,
            display_name=payload.display_name,
            latitude=payload.location.lat if payload.location else None,
            longitude=payload.location.lng if payload.location else None,
            capacity=payload.capacity if payload.role == Role.RIDER else 1,
        )
        session.add(actor)
    await session.refresh(actor)
    return AuthResponse(access_token=issue_token(actor.id, actor.role), actor=actor)


@app.post("/api/auth/login", response_model=AuthResponse)
async def login(payload: LoginRequest, session: AsyncSession = Depends(db_session)) -> AuthResponse:
    actor = await session.scalar(select(Actor).where(Actor.email == str(payload.email).lower()))
    if actor is None or not verify_password(payload.password, actor.password_hash):
        raise HTTPException(status_code=401, detail="Email or password is incorrect")
    return AuthResponse(access_token=issue_token(actor.id, actor.role), actor=actor)


@app.get("/api/auth/me", response_model=ActorProfile)
async def me(actor: Actor = Depends(current_actor)) -> Actor:
    return actor


@app.post("/api/eval/actors", response_model=EvalActorsResponse, response_model_exclude_none=True)
async def eval_actors(
    payload: EvalActorsRequest, session: AsyncSession = Depends(db_session)
) -> EvalActorsResponse:
    if not settings().enable_eval_endpoints:
        raise HTTPException(status_code=404, detail="Evaluation endpoints are disabled")

    result: dict[str, list[EvalActor]] = {"riders": [], "restaurants": [], "customers": []}
    specifications = (
        ("riders", payload.riders, Role.RIDER),
        ("restaurants", payload.restaurants, Role.RESTAURANT),
        ("customers", payload.customers, Role.CUSTOMER),
    )
    async with session.begin():
        for group, count, role in specifications:
            for index in range(count):
                offset = (index + 1) * 0.0001
                actor = Actor(
                    email=f"eval-{role}-{uuid4()}@tomato.invalid",
                    password_hash=hash_password("evaluation-only"),
                    role=role,
                    display_name=f"Evaluation {role.title()} {index + 1}",
                    latitude=payload.near.lat + offset if role != Role.CUSTOMER else None,
                    longitude=payload.near.lng + offset if role != Role.CUSTOMER else None,
                    capacity=payload.rider_capacity if role == Role.RIDER else 1,
                )
                session.add(actor)
                await session.flush()
                result[group].append(
                    EvalActor(
                        id=actor.id,
                        token=issue_token(actor.id, actor.role),
                        capacity=actor.capacity if role == Role.RIDER else None,
                    )
                )
    return EvalActorsResponse(**result)


@app.post("/api/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order_route(
    payload: CreateOrderRequest,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    actor: Actor = Depends(require_role(Role.CUSTOMER)),
    session: AsyncSession = Depends(db_session),
) -> JSONResponse:
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key header is required")
    order, replay = await create_order(
        session,
        actor,
        payload.restaurant_id,
        idempotency_key,
        payload.dropoff_lat,
        payload.dropoff_lng,
        [item.model_dump(mode="json") for item in payload.items],
    )
    return JSONResponse(
        status_code=200 if replay else 201,
        content=json.loads(OrderResponse(**order_payload(order)).model_dump_json()),
    )


@app.get("/api/orders/{order_id}", response_model=OrderResponse)
async def get_order(
    order_id: str, actor: Actor = Depends(current_actor), session: AsyncSession = Depends(db_session)
) -> dict:
    order = await read_order_for_actor(session, order_id, actor)
    return order_payload(order)


@app.post("/api/orders/{order_id}/status", response_model=OrderResponse)
async def order_status(
    order_id: str,
    payload: StatusUpdateRequest,
    actor: Actor = Depends(current_actor),
    session: AsyncSession = Depends(db_session),
) -> dict:
    order = await update_order_status(session, order_id, actor, payload.status)
    if payload.status == OrderStatus.READY:
        celery_app.send_task("tomato.dispatch_order", [order.id])
    return order_payload(order)


@app.post("/api/payments/webhook")
async def payment_webhook(
    request: Request,
    x_signature: Annotated[str | None, Header(alias="X-Signature")] = None,
    session: AsyncSession = Depends(db_session),
) -> dict:
    raw_body = await request.body()
    if not valid_signature(x_signature, raw_body):
        raise HTTPException(status_code=401, detail="Webhook signature is invalid or stale")
    try:
        payload = PaymentWebhook.model_validate_json(raw_body)
        order_id = str(payload.data["order_id"])
        amount = Decimal(str(payload.data["amount"]))
    except (KeyError, InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Webhook payload is invalid") from exc
    order, replay = await process_payment(session, payload.id, order_id, amount, raw_body)
    return {"id": payload.id, "processed": not replay, "order": order_payload(order)}


@app.post("/api/riders/{rider_id}/location", response_model=RiderLocationResponse)
async def update_location(
    rider_id: str,
    payload: RiderLocationRequest,
    actor: Actor = Depends(require_role(Role.RIDER)),
    session: AsyncSession = Depends(db_session),
) -> RiderLocationResponse:
    if actor.id != rider_id:
        raise HTTPException(status_code=403, detail="A rider can update only their own location")
    latitude, longitude, online = await record_location(session, actor, payload.lat, payload.lng)
    return RiderLocationResponse(rider_id=rider_id, online=online, lat=latitude, lng=longitude)


@app.get("/api/riders/{rider_id}/location", response_model=RiderLocationResponse)
async def get_location(
    rider_id: str,
    actor: Actor = Depends(current_actor),
) -> RiderLocationResponse:
    if actor.role not in {Role.ADMIN, Role.RIDER} and actor.id != rider_id:
        raise HTTPException(status_code=403, detail="Location is restricted")
    from app.realtime import rider_location

    latitude, longitude, online = await rider_location(rider_id)
    return RiderLocationResponse(rider_id=rider_id, online=online, lat=latitude, lng=longitude)


@app.get("/api/riders/{rider_id}/offers", response_model=RiderOffersResponse)
async def rider_offers(
    rider_id: str,
    actor: Actor = Depends(require_role(Role.RIDER)),
    session: AsyncSession = Depends(db_session),
) -> RiderOffersResponse:
    if actor.id != rider_id:
        raise HTTPException(status_code=403, detail="A rider can see only their own offers")
    offers = await session.scalars(
        select(DispatchOffer).where(
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == OfferStatus.PENDING,
            DispatchOffer.expires_at > datetime.now(UTC),
        )
    )
    return RiderOffersResponse(
        offers=[OfferResponse(offer_id=offer.id, order_id=offer.order_id) for offer in offers]
    )


@app.post("/api/riders/{rider_id}/offers/{offer_id}/accept", response_model=OrderResponse)
async def rider_offer_accept(
    rider_id: str,
    offer_id: str,
    actor: Actor = Depends(require_role(Role.RIDER)),
    session: AsyncSession = Depends(db_session),
) -> dict:
    if actor.id != rider_id:
        raise HTTPException(status_code=403, detail="A rider can accept only their own offer")
    return order_payload(await accept_offer(session, actor, offer_id))


@app.post("/api/riders/{rider_id}/offers/{offer_id}/decline")
async def rider_offer_decline(
    rider_id: str,
    offer_id: str,
    actor: Actor = Depends(require_role(Role.RIDER)),
    session: AsyncSession = Depends(db_session),
) -> dict:
    if actor.id != rider_id:
        raise HTTPException(status_code=403, detail="A rider can decline only their own offer")
    return {"order_id": await decline_offer(session, actor, offer_id), "declined": True}


@app.get("/api/orders/{order_id}/track")
async def track_order(
    order_id: str, actor: Actor = Depends(current_actor), session: AsyncSession = Depends(db_session)
) -> StreamingResponse:
    order = await read_order_for_actor(session, order_id, actor)
    snapshot = await tracking_snapshot(order)

    async def event_stream() -> AsyncIterator[str]:
        yield f"event: snapshot\ndata: {json.dumps(snapshot, default=str)}\n\n"
        if order.status in {OrderStatus.DELIVERED, OrderStatus.CANCELLED}:
            return
        pubsub = redis_client().pubsub()
        await pubsub.subscribe(f"tomato:order:{order_id}")
        try:
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=15.0)
                if message is None:
                    yield ": keepalive\n\n"
                    continue
                data = json.loads(message["data"])
                yield f"event: update\ndata: {json.dumps(data, default=str)}\n\n"
                if data.get("status") in {OrderStatus.DELIVERED, OrderStatus.CANCELLED}:
                    return
        finally:
            await pubsub.unsubscribe(f"tomato:order:{order_id}")
            await pubsub.aclose()

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/support/ask", response_model=SupportAskResponse)
async def support_ask(
    payload: SupportAskRequest,
    actor: Actor = Depends(current_actor),
    session: AsyncSession = Depends(db_session),
) -> SupportAskResponse:
    order = await read_order_for_actor(session, payload.order_id, actor)
    answer, delay_reason = await grounded_support(session, order)
    return SupportAskResponse(answer=answer, delay_reason=delay_reason, sources=["postgres:orders", "redis:rider-location"])


@app.get("/api/dispatch/surge")
async def surge(lat: float, lng: float) -> dict:
    # The first live release exposes the score contract; dispatch remains capacity-first.
    return {"lat": lat, "lng": lng, "multiplier": 1.0}

