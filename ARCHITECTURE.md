# Architecture

## Components

```text
Client
  │  HTTP + JWT                         Redis
  ▼                                      │ GEO, rider heartbeat, Pub/Sub
FastAPI ────────── PostgreSQL            │
  │ durable state       │                │
  └── queue dispatch ───┼──► Celery worker┘
                         │
                         └── actors, orders, offers, payment events
```

The API is the write boundary for orders and payment events. A `READY` transition enqueues dispatch rather than calculating a rider in the HTTP request. This isolates client latency from Redis searches, queue retries, and expiration handling.

## Data ownership

| Store | Contents | Why |
| --- | --- | --- |
| PostgreSQL | actors, orders, dispatch offers, idempotency keys, payment events | transactionality, auditability, row locks |
| Redis | active rider GEO positions, 60-second online keys, SSE Pub/Sub, rate counters | high-frequency writes and fan-out |
| Celery | dispatch and offer-expiry work | asynchronous execution and retry boundary |

## Order state machine

```text
PLACED --payment verified--> ACCEPTED --restaurant--> READY
READY --assigned rider--> PICKED_UP --assigned rider--> DELIVERED
PLACED / ACCEPTED --authorized cancel--> CANCELLED
```

Only the payment webhook may create `ACCEPTED`; ordinary users cannot skip payment. The restaurant can mark an accepted order ready. The rider assigned on the accepted offer is the only actor who can mark pickup and delivery.

## Concurrency choices

Dispatch and offer acceptance both lock the order row. Acceptance then locks the rider row before checking capacity and increasing `active_load`. A second simultaneous acceptance waits, observes `order.rider_id`, and receives a conflict response. Pending offers for that order are expired in the same transaction.

An offer has an expiry timestamp and a Celery countdown task. Acceptance rechecks expiry under the row lock, so accepting precisely after the timeout cannot assign an order. The expiry task changes the offer state first and then asks the dispatcher for the next candidate.

## Tracking and ETA

Riders write `GEOADD` plus a 60-second heartbeat key every location ping. Delivery order streams subscribe to a Redis order-specific channel. The initial event is a snapshot from PostgreSQL plus Redis; each later location or status mutation publishes an update. ETA is straight-line remaining distance using a conservative 22 km/h city estimate; a routing service can replace this implementation without changing the event contract.

