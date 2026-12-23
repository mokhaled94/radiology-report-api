"""API keys: 256 random bits, shown once, stored only as a SHA-256 hash.

A fast hash is fine here because the keys are random. Passwords would need a slow one.
"""

import argparse
import asyncio
import hashlib
import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import get_settings
from .db import ApiKey, Base


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def create_key(session: AsyncSession, name: str) -> str:
    key = f"rr_{secrets.token_urlsafe(32)}"
    session.add(ApiKey(name=name, key_hash=hash_key(key)))
    await session.commit()
    return key


async def find_key(session: AsyncSession, key: str) -> ApiKey | None:
    query = select(ApiKey).where(ApiKey.key_hash == hash_key(key), ApiKey.active)
    return await session.scalar(query)


async def _command(action: str, name: str) -> None:
    engine = create_async_engine(get_settings().database_url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine)() as session:
        if action == "create":
            print(f"Key for {name} (shown once): {await create_key(session, name)}")
        else:
            rows = (await session.scalars(select(ApiKey).where(ApiKey.name == name))).all()
            for row in rows:
                row.active = False
            await session.commit()
            print(f"Revoked {len(rows)} key(s) named {name}")
    await engine.dispose()


def main() -> None:
    ap = argparse.ArgumentParser(description="Create or revoke API keys")
    ap.add_argument("action", choices=["create", "revoke"])
    ap.add_argument("name")
    args = ap.parse_args()
    asyncio.run(_command(args.action, args.name))


if __name__ == "__main__":
    main()
