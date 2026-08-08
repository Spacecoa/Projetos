"""Configuração da loja (tenant) via API."""

from __future__ import annotations

from fastapi import APIRouter, status
from sqlalchemy import select

from app.api.deps import AdminUser, CurrentStore, DBSession, ReadOnlyUser
from app.core.exceptions import ConflictError
from app.core.logging import logger
from app.models.store import Store
from app.schemas.store import StoreCreate, StoreResponse, StoreUpdate

router = APIRouter(prefix="/store", tags=["loja"])


@router.get("/config", response_model=StoreResponse, summary="Configuração da loja")
async def get_store_config(store: CurrentStore, _user: ReadOnlyUser) -> StoreResponse:
    """Retorna a configuração da loja do usuário autenticado."""
    payload = StoreResponse.model_validate(store)
    payload.is_open = store.is_open_at()
    return payload


@router.put("/config", response_model=StoreResponse, summary="Atualiza a configuração")
async def update_store_config(
    payload: StoreUpdate, session: DBSession, store: CurrentStore, user: AdminUser
) -> StoreResponse:
    """Atualiza a configuração da loja.

    Toda alteração aqui muda o comportamento do agente na próxima mensagem: o
    system prompt é montado a partir destes campos a cada turno.
    """
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(store, field, value)

    await session.flush()
    logger.info(
        "Configuração da loja atualizada",
        store_id=str(store.id),
        fields=sorted(data.keys()),
        by=user.email,
    )

    response = StoreResponse.model_validate(store)
    response.is_open = store.is_open_at()
    return response


@router.post(
    "",
    response_model=StoreResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Cadastra uma loja",
)
async def create_store(payload: StoreCreate, session: DBSession, user: AdminUser) -> StoreResponse:
    """Cadastra uma nova loja (tenant).

    Raises:
        ConflictError: Slug já utilizado.
    """
    slug = payload.resolved_slug()

    existing = await session.execute(select(Store).where(Store.slug == slug))
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"Já existe uma loja com o slug '{slug}'")

    data = payload.model_dump(exclude={"slug"})
    store = Store(slug=slug, **data)
    session.add(store)
    await session.flush()

    logger.info("Loja cadastrada", slug=slug, name=store.name, by=user.email)

    response = StoreResponse.model_validate(store)
    response.is_open = store.is_open_at()
    return response
