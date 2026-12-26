"""Queue workers deliberately perform dispatch outside HTTP request lifetimes."""

import asyncio

from celery import Celery

from app.config import settings

celery_app = Celery(
    "tomato_live",
    broker=settings().celery_broker_url,
    backend=settings().celery_result_backend,
)
celery_app.conf.task_ignore_result = True

# A Celery prefork child processes tasks serially. Reuse its event loop so the
# async SQLAlchemy and Redis pools are not reused across closed event loops.
_worker_loop: asyncio.AbstractEventLoop | None = None


def run_async(coro):
    global _worker_loop
    if _worker_loop is None or _worker_loop.is_closed():
        _worker_loop = asyncio.new_event_loop()
    return _worker_loop.run_until_complete(coro)


@celery_app.task(name="tomato.dispatch_order")
def dispatch_order(order_id: str) -> None:
    from app.services import create_dispatch_offer

    run_async(create_dispatch_offer(order_id))


@celery_app.task(name="tomato.expire_offer")
def expire_offer_task(offer_id: str) -> None:
    from app.services import expire_offer

    run_async(expire_offer(offer_id))

