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


@celery_app.task(name="tomato.dispatch_order")
def dispatch_order(order_id: str) -> None:
    from app.services import create_dispatch_offer

    asyncio.run(create_dispatch_offer(order_id))


@celery_app.task(name="tomato.expire_offer")
def expire_offer_task(offer_id: str) -> None:
    from app.services import expire_offer

    asyncio.run(expire_offer(offer_id))

