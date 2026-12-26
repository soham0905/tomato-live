# Tomato Live

Tomato Live is a backend for payment-gated food orders, rider dispatch, and live delivery tracking. It is designed around one important boundary: requests record facts quickly, while Celery workers perform rider selection outside the request lifecycle.

## Live deployment

- API: https://tomato-live-production-eb73bcf4.up.railway.app
- Swagger / OpenAPI documentation: https://tomato-live-production-eb73bcf4.up.railway.app/docs
- Health check: https://tomato-live-production-eb73bcf4.up.railway.app/health

## Running locally

Requirements: Docker Desktop with Linux containers enabled.

```powershell
Copy-Item .env.example .env
docker compose up --build -d
```

Open the API documentation at `http://localhost:8001/docs`.

The project starts PostgreSQL, Redis, the API, and one Celery worker. Tables are created during API startup for this first release. To stop the stack without deleting local data:

```powershell
docker compose down
```

## Environment settings

Copy `.env.example`; do not commit `.env`.

For the competition deployment, configure these values in the hosting provider rather than source control:

```text
ENABLE_EVAL_ENDPOINTS=true
PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test
JWT_SECRET=<long-random-value>
BOOTSTRAP_ADMIN_EMAIL=<admin-email>
BOOTSTRAP_ADMIN_PASSWORD=<unique-long-password>
DATABASE_URL=<managed-postgres-asyncpg-url>
DATABASE_URL_SYNC=<managed-postgres-psycopg-url>
REDIS_URL=<managed-redis-url-db-0>
CELERY_BROKER_URL=<managed-redis-url-db-1>
CELERY_RESULT_BACKEND=<managed-redis-url-db-2>
```

The known webhook secret is intentionally a deployment setting so signed evaluator requests can be verified without storing a real private key in Git.

## Main flow

1. Register a customer, restaurant, and rider through `/api/auth/register`, then use `/api/auth/login`.
2. Customer creates an order using `POST /api/orders` with an `Idempotency-Key` header.
3. A payment provider signs `POST /api/payments/webhook`; payment moves `PLACED` to `ACCEPTED` once.
4. Restaurant moves the order to `READY`; that request queues dispatch and returns immediately.
5. Rider sends location pings, receives a nearest-rider offer, and accepts it atomically.
6. Customer reads `GET /api/orders/{id}/track` as an SSE stream for status, position, and ETA updates.

`POST /api/eval/actors` is purposely environment-gated. With `ENABLE_EVAL_ENDPOINTS=true`, it makes signed evaluation actors and returns their tokens without a shared testing password.

## Security and operational notes

- Passwords use PBKDF2-HMAC-SHA256 with a random salt; access tokens are short-lived HS256 JWTs.
- A payment is accepted only after HMAC validation, a five-minute clock check, an amount check, and an idempotent event insert.
- Redis uses GEOSEARCH for rider candidates and an expiring online key for 60-second rider liveness.
- PostgreSQL row locks cover order, offer, and rider capacity updates. The accepted offer expires every competing pending offer for the order.
- A lightweight Redis-backed rate limit protects API traffic. Failure of the limiter does not hide a durable-order outage.

## API test hooks

The contract used by automated evaluation is preserved:

- `POST /api/eval/actors`
- `GET /api/riders/{id}/offers`
- `POST /api/payments/webhook` with `X-Signature: t=<seconds>,v1=<hmac>`
- `GET /api/orders/{id}/track` for SSE

## Feature status and verification

| Requirement | Status | Local verification |
| --- | --- | --- |
| M1 roles, JWT, validation, consistent errors | implemented | register/login and protected-route checks |
| M2 payment-gated state machine and idempotency | implemented | repeated order key and illegal transition checks |
| M3 Redis GEO rider locations and 60-second presence | implemented | rider location endpoint and Redis TTL |
| M4 queued dispatch, expiry and lock-safe acceptance | implemented | payment-to-offer-to-accept smoke test |
| M5 SSE tracking with rider location and ETA | implemented | `GET /api/orders/{id}/track` snapshot and updates |
| M6 signed, replay-safe payment webhook | implemented | valid, forged and repeated event checks |
| M7 grounded support and delay classification | partial: deterministic, not AI tool calling | Returns order-based answers; AI integration and end-to-end evaluation remain outstanding |

The verification claims above were reported in a previous local session and have not yet been
reproduced on the current deployment. Unit tests using fakes cover capacity release, worker
loop reuse and candidate selection; they do not establish race safety or load performance.

There are intentionally no committed shared test credentials. For local API testing, call
`POST /api/eval/actors` only when `ENABLE_EVAL_ENDPOINTS=true`; it creates short-lived
evaluation actors and returns their JWTs. For a manually configured admin login, set
`BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` in the deployment environment.

## Test and simulator commands

```powershell
# Contract and concurrency-focused tests (inside a development environment)
$env:TOMATO_TEST_BASE_URL='http://localhost:8001'; pytest -m integration

# Generates configurable evaluation traffic against a running local or deployed API
python scripts/simulate_load.py --base-url http://localhost:8001 --riders 100 --orders 200
```

The simulator uses the evaluation endpoint, sends real location pings and payment webhooks,
then reports created orders and accepted assignments. Do not enable that endpoint in a
public production environment other than the evaluator deployment.

## AI usage log

AI assistance was used for design review, test planning, documentation drafting and code
explanations. Every generated change must be reviewed, tested and understood by the submitter
before it is shipped. The runtime support endpoint does not invent order facts: it reads the
authoritative order and rider-location stores and returns a status-specific answer with a
delay classification.

## Next engineering steps

A small host can run the API and a separate Celery process using `python -m app.entrypoint`.
Set the deployment URLs to PostgreSQL and Redis, expose the HTTP port, and make sure the
queue worker stays alive. A deployment has not yet been independently verified.

Replace startup `create_all` with versioned Alembic migrations; add real AI tool calling;
verify the load and race tests on the live host; and implement and test surge-aware routing
and route-aware batching before claiming those bonus features.

