"""Database engines and transaction helpers."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings


class Base(DeclarativeBase):
    pass


engine = create_async_engine(settings().database_url, pool_pre_ping=True)
Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def db_session() -> AsyncIterator[AsyncSession]:
    async with Session() as session:
        yield session


async def initialise_database() -> None:
    # Import before create_all so SQLAlchemy knows every table.
    import app.models  # noqa: F401

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await bootstrap_admin()


async def bootstrap_admin() -> None:
    """Create a configured administrator once; regular registration cannot mint admins."""
    from sqlalchemy import select

    from app.models import Actor, Role
    from app.security import hash_password

    config = settings()
    if not config.bootstrap_admin_email or not config.bootstrap_admin_password:
        return
    async with Session() as session:
        existing = await session.scalar(
            select(Actor).where(Actor.email == config.bootstrap_admin_email.lower())
        )
        if existing is None:
            session.add(
                Actor(
                    email=config.bootstrap_admin_email.lower(),
                    password_hash=hash_password(config.bootstrap_admin_password),
                    role=Role.ADMIN,
                    display_name="Tomato Administrator",
                )
            )
            await session.commit()

