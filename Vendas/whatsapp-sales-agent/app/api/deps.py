"""Dependências injetáveis do FastAPI: sessão, Redis, serviços e autenticação."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

import redis.asyncio as aioredis
from fastapi import Depends, Header, Path, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.exceptions import AuthenticationError, AuthorizationError, NotFoundError
from app.core.logging import logger, store_id_ctx
from app.core.security import RateLimiter, decode_token, has_permission
from app.database import SessionLocal, get_redis
from app.models.store import Store, User
from app.services.analytics_service import AnalyticsService
from app.services.catalog_service import CatalogService
from app.services.conversation_service import ConversationService
from app.services.human_handoff_service import HumanHandoffService
from app.services.llm_service import LLMService
from app.services.order_service import OrderService
from app.services.whatsapp_service import WhatsAppService
from app.utils.constants import UserRole

#: ``auto_error=False`` permite devolver o erro no formato padrão da API.
bearer_scheme = HTTPBearer(auto_error=False, description="Token JWT de acesso")


# ---------------------------------------------------------------------------
# Infraestrutura
# ---------------------------------------------------------------------------


async def get_db() -> AsyncIterator[AsyncSession]:
    """Fornece uma sessão transacional por requisição.

    Commit ao final se nada falhar; rollback em caso de exceção.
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


async def get_redis_client(request: Request) -> aioredis.Redis:
    """Cliente Redis compartilhado da aplicação."""
    client = getattr(request.app.state, "redis", None)
    if client is None:
        client = await get_redis()
        request.app.state.redis = client
    return client


DBSession = Annotated[AsyncSession, Depends(get_db)]
RedisClient = Annotated[aioredis.Redis, Depends(get_redis_client)]


# ---------------------------------------------------------------------------
# Autenticação e RBAC
# ---------------------------------------------------------------------------


async def get_current_user(
    session: DBSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> User:
    """Resolve o usuário autenticado a partir do JWT.

    Raises:
        AuthenticationError: Token ausente, inválido ou usuário inativo.
    """
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Token de acesso não informado")

    payload = decode_token(credentials.credentials, expected_type="access")
    user_id = payload.get("sub")
    try:
        parsed_id = uuid.UUID(str(user_id))
    except (ValueError, TypeError) as exc:
        raise AuthenticationError("Token com identificador inválido") from exc

    user = await session.get(User, parsed_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Usuário inativo ou inexistente")

    store_id_ctx.set(str(user.store_id))
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_role(minimum: UserRole):
    """Cria uma dependência que exige um papel mínimo (RBAC).

    Args:
        minimum: Papel mínimo necessário.

    Returns:
        Dependência do FastAPI que devolve o usuário autorizado.
    """

    async def _check(user: CurrentUser) -> User:
        if not has_permission(user.role, minimum):
            logger.warning(
                "Acesso negado por RBAC",
                user=user.email,
                role=user.role.value,
                required=minimum.value,
            )
            raise AuthorizationError(f"Esta operação exige o papel '{minimum.value}' ou superior")
        return user

    return _check


require_admin = require_role(UserRole.ADMIN)
require_manager = require_role(UserRole.MANAGER)
require_attendant = require_role(UserRole.ATTENDANT)
require_readonly = require_role(UserRole.READONLY)

AdminUser = Annotated[User, Depends(require_admin)]
ManagerUser = Annotated[User, Depends(require_manager)]
AttendantUser = Annotated[User, Depends(require_attendant)]
ReadOnlyUser = Annotated[User, Depends(require_readonly)]


# ---------------------------------------------------------------------------
# Tenant
# ---------------------------------------------------------------------------


async def get_current_store(session: DBSession, user: CurrentUser) -> Store:
    """Loja do usuário autenticado (escopo multi-tenant do painel).

    Raises:
        NotFoundError: Loja inexistente.
        AuthorizationError: Loja desativada.
    """
    store = await session.get(Store, user.store_id)
    if store is None:
        raise NotFoundError("Loja", user.store_id)
    if not store.is_active:
        raise AuthorizationError("Esta loja está desativada")

    store_id_ctx.set(str(store.id))
    return store


CurrentStore = Annotated[Store, Depends(get_current_store)]


async def get_store_by_slug(session: DBSession, slug: Annotated[str, Path()]) -> Store:
    """Resolve a loja pelo slug (rotas públicas de webhook)."""
    result = await session.execute(select(Store).where(Store.slug == slug))
    store = result.scalar_one_or_none()
    if store is None or not store.is_active:
        raise NotFoundError("Loja", slug)

    store_id_ctx.set(str(store.id))
    return store


async def resolve_webhook_store(
    session: DBSession,
    x_store_slug: Annotated[str | None, Header(alias="X-Store-Slug")] = None,
    x_store_id: Annotated[str | None, Header(alias="X-Store-ID")] = None,
) -> Store:
    """Identifica a loja destinatária de um webhook.

    A resolução tenta, nesta ordem: header de slug, header de ID e, por fim, a
    única loja ativa cadastrada — o que cobre a instalação single-tenant sem
    exigir configuração extra.

    Raises:
        NotFoundError: Nenhuma loja identificável.
    """
    if x_store_slug:
        result = await session.execute(
            select(Store).where(Store.slug == x_store_slug, Store.is_active.is_(True))
        )
        store = result.scalar_one_or_none()
        if store is not None:
            store_id_ctx.set(str(store.id))
            return store

    if x_store_id:
        try:
            store = await session.get(Store, uuid.UUID(x_store_id))
        except (ValueError, TypeError):
            store = None
        if store is not None and store.is_active:
            store_id_ctx.set(str(store.id))
            return store

    result = await session.execute(select(Store).where(Store.is_active.is_(True)).limit(2))
    stores = list(result.scalars().all())
    if len(stores) == 1:
        store_id_ctx.set(str(stores[0].id))
        return stores[0]

    raise NotFoundError(
        "Loja",
        "informe o header X-Store-Slug (há mais de uma loja ativa cadastrada)",
    )


# ---------------------------------------------------------------------------
# Serviços
# ---------------------------------------------------------------------------


async def get_llm_service(redis_client: RedisClient) -> LLMService:
    """Serviço de LLM com cache Redis habilitado."""
    return LLMService(redis_client=redis_client)


async def get_whatsapp_service(request: Request, redis_client: RedisClient) -> WhatsAppService:
    """Serviço de WhatsApp reaproveitando o cliente HTTP da aplicação."""
    return WhatsAppService(
        client=getattr(request.app.state, "http_client", None),
        redis_client=redis_client,
    )


async def get_catalog_service(session: DBSession) -> CatalogService:
    """Serviço de catálogo."""
    return CatalogService(session)


async def get_order_service(session: DBSession) -> OrderService:
    """Serviço de pedidos."""
    return OrderService(session)


async def get_analytics_service(session: DBSession) -> AnalyticsService:
    """Serviço de analytics."""
    return AnalyticsService(session)


async def get_handoff_service(session: DBSession) -> HumanHandoffService:
    """Serviço de handoff humano."""
    return HumanHandoffService(session)


async def get_conversation_service(
    session: DBSession,
    llm: Annotated[LLMService, Depends(get_llm_service)],
    whatsapp: Annotated[WhatsAppService, Depends(get_whatsapp_service)],
) -> ConversationService:
    """Orquestrador de conversas com todos os serviços injetados."""
    return ConversationService(session, llm_service=llm, whatsapp_service=whatsapp)


LLMServiceDep = Annotated[LLMService, Depends(get_llm_service)]
WhatsAppServiceDep = Annotated[WhatsAppService, Depends(get_whatsapp_service)]
CatalogServiceDep = Annotated[CatalogService, Depends(get_catalog_service)]
OrderServiceDep = Annotated[OrderService, Depends(get_order_service)]
AnalyticsServiceDep = Annotated[AnalyticsService, Depends(get_analytics_service)]
HandoffServiceDep = Annotated[HumanHandoffService, Depends(get_handoff_service)]
ConversationServiceDep = Annotated[ConversationService, Depends(get_conversation_service)]


# ---------------------------------------------------------------------------
# Rate limit por telefone
# ---------------------------------------------------------------------------


async def enforce_phone_rate_limit(redis_client: RedisClient, phone: str) -> None:
    """Aplica o limite de mensagens por telefone.

    Raises:
        RateLimitError: Limite excedido.
    """
    limiter = RateLimiter(redis_client, prefix="ratelimit:phone")
    await limiter.enforce(phone, limit=settings.rate_limit_per_phone, window_seconds=60)


async def get_pagination(page: int = 1, page_size: int = 20) -> dict[str, Any]:
    """Parâmetros de paginação normalizados."""
    page = max(1, page)
    page_size = min(100, max(1, page_size))
    return {"page": page, "page_size": page_size, "offset": (page - 1) * page_size}


Pagination = Annotated[dict[str, Any], Depends(get_pagination)]
