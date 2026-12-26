# Tomato Live

Tomato Live is a backend for payment-gated food orders, rider dispatch, and live delivery tracking. It is designed around one important boundary: requests record facts quickly, while Celery workers perform rider selection outside the request lifecycle.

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

## Next engineering steps

The deployment version should replace startup `create_all` with versioned Alembic migrations, add metrics around queue lag and offer acceptance, and introduce a route-aware batching scorer only after capacity invariants have production monitoring.

