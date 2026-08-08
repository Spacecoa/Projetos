"""Infraestrutura de acesso a dados: engine assíncrono, sessões e Redis."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.config import settings
from app.core.logging import logger

# ---------------------------------------------------------------------------
# PostgreSQL
# ---------------------------------------------------------------------------


def _engine_kwargs() -> dict[str, Any]:
    """Parâmetros do engine conforme o dialeto e o ambiente."""
    kwargs: dict[str, Any] = {
        "echo": settings.database_echo,
        "future": True,
        "pool_pre_ping": True,
    }
    if settings.database_url.startswith("sqlite"):
        # SQLite (testes) não suporta o pool com checkout concorrente.
        kwargs["poolclass"] = NullPool
    else:
        kwargs.update(
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_recycle=1800,
        )
    return kwargs


engine: AsyncEngine = create_async_engine(settings.database_url, **_engine_kwargs())

#: Factory de sessões. ``expire_on_commit=False`` mantém os objetos utilizáveis
#: depois do commit, o que evita I/O extra ao serializar respostas.
SessionLocal: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Contexto transacional para uso fora do ciclo de requisição (Celery).

    Faz commit ao sair sem erro e rollback em caso de exceção.
    """
    async with SessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def check_database() -> dict[str, Any]:
    """Executa ``SELECT 1`` para verificar a saúde do banco."""
    from sqlalchemy import text

    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return {"status": "healthy"}
    except Exception as exc:  # noqa: BLE001 - resultado reportado ao health check
        logger.error("Health check do banco falhou", error=str(exc))
        return {"status": "unhealthy", "error": str(exc)}


async def dispose_engine() -> None:
    """Fecha o pool de conexões (chamado no shutdown)."""
    await engine.dispose()
    logger.info("Pool de conexões do PostgreSQL encerrado")


# ---------------------------------------------------------------------------
# Redis
# ---------------------------------------------------------------------------

_redis_client: aioredis.Redis | None = None


def create_redis_client() -> aioredis.Redis:
    """Cria um cliente Redis com decodificação automática de strings."""
    return aioredis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
        retry_on_timeout=True,
        health_check_interval=30,
        max_connections=50,
    )


async def get_redis() -> aioredis.Redis:
    """Retorna o cliente Redis compartilhado do processo (singleton)."""
    global _redis_client
    if _redis_client is None:
        _redis_client = create_redis_client()
    return _redis_client


async def check_redis(client: aioredis.Redis | None = None) -> dict[str, Any]:
    """Executa ``PING`` para verificar a saúde do Redis."""
    try:
        redis_client = client or await get_redis()
        await redis_client.ping()
        return {"status": "healthy"}
    except Exception as exc:  # noqa: BLE001 - resultado reportado ao health check
        logger.error("Health check do Redis falhou", error=str(exc))
        return {"status": "unhealthy", "error": str(exc)}


async def close_redis() -> None:
    """Encerra a conexão Redis compartilhada."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None
        logger.info("Conexão com o Redis encerrada")


async def init_models() -> None:
    """Cria as tabelas a partir dos metadados.

    Usado apenas em testes e no bootstrap de desenvolvimento; em produção as
    tabelas vêm das migrações do Alembic.
    """
    from app.models import Base  # import tardio: registra todos os modelos

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    logger.info("Schema criado a partir dos metadados")
