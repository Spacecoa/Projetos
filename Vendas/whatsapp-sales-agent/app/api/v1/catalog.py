"""CRUD e busca de produtos do catálogo."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Query, status
from sqlalchemy import select

from app.api.deps import (
    CatalogServiceDep,
    CurrentStore,
    DBSession,
    ManagerUser,
    Pagination,
    ReadOnlyUser,
)
from app.core.exceptions import ConflictError, NotFoundError
from app.core.logging import logger
from app.models.product import Product
from app.schemas.common import MessageResponse, PaginatedResponse
from app.schemas.product import (
    BulkStockUpdate,
    ProductCreate,
    ProductResponse,
    ProductUpdate,
)
from app.utils.constants import RelationType

router = APIRouter(prefix="/catalog", tags=["catálogo"])


@router.get(
    "/products",
    response_model=PaginatedResponse[ProductResponse],
    summary="Lista e busca produtos",
)
async def list_products(
    session: DBSession,
    store: CurrentStore,
    catalog: CatalogServiceDep,
    pagination: Pagination,
    _user: ReadOnlyUser,
    q: Annotated[str | None, Query(description="Busca full-text")] = None,
    category: Annotated[str | None, Query()] = None,
    subcategory: Annotated[str | None, Query()] = None,
    min_price: Annotated[Decimal | None, Query(ge=0)] = None,
    max_price: Annotated[Decimal | None, Query(ge=0)] = None,
    in_stock_only: Annotated[bool, Query()] = False,
) -> PaginatedResponse[ProductResponse]:
    """Lista produtos da loja com filtros e paginação."""
    products = await catalog.search_products(
        store.id,
        query=q,
        category=category,
        subcategory=subcategory,
        min_price=min_price,
        max_price=max_price,
        in_stock_only=in_stock_only,
        limit=pagination["page_size"],
        offset=pagination["offset"],
    )
    total = await catalog.count_products(store.id)

    return PaginatedResponse.create(
        [ProductResponse.model_validate(product) for product in products],
        total=total,
        page=pagination["page"],
        page_size=pagination["page_size"],
    )


@router.get("/categories", response_model=list[str], summary="Lista as categorias")
async def list_categories(
    store: CurrentStore, catalog: CatalogServiceDep, _user: ReadOnlyUser
) -> list[str]:
    """Categorias distintas com produtos ativos."""
    return await catalog.list_categories(store.id)


@router.get(
    "/products/{product_id}",
    response_model=ProductResponse,
    summary="Detalha um produto",
)
async def get_product(
    product_id: uuid.UUID,
    store: CurrentStore,
    catalog: CatalogServiceDep,
    _user: ReadOnlyUser,
) -> ProductResponse:
    """Retorna um produto da loja.

    Raises:
        NotFoundError: Produto inexistente na loja.
    """
    product = await catalog.get_product_by_id(store.id, product_id)
    if product is None:
        raise NotFoundError("Produto", product_id)
    return ProductResponse.model_validate(product)


@router.get(
    "/products/{product_id}/related",
    response_model=list[ProductResponse],
    summary="Produtos relacionados",
)
async def get_related(
    product_id: uuid.UUID,
    store: CurrentStore,
    catalog: CatalogServiceDep,
    _user: ReadOnlyUser,
    relation: Annotated[RelationType, Query()] = RelationType.CROSS_SELL,
    limit: Annotated[int, Query(ge=1, le=10)] = 3,
) -> list[ProductResponse]:
    """Sugestões de cross-sell ou up-sell para um produto."""
    products = await catalog.get_related_products(
        store.id, product_id, relation=relation, limit=limit
    )
    return [ProductResponse.model_validate(product) for product in products]


@router.post(
    "/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Cadastra um produto",
)
async def create_product(
    payload: ProductCreate,
    session: DBSession,
    store: CurrentStore,
    user: ManagerUser,
) -> ProductResponse:
    """Cadastra um produto na loja.

    Raises:
        ConflictError: SKU já existente na loja.
    """
    existing = await session.execute(
        select(Product).where(Product.store_id == store.id, Product.sku == payload.sku)
    )
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"Já existe um produto com o SKU {payload.sku}")

    product = Product(store_id=store.id, **payload.model_dump())
    product.refresh_stock_status()

    session.add(product)
    await session.flush()

    logger.info("Produto cadastrado", sku=product.sku, store_id=str(store.id), by=user.email)
    return ProductResponse.model_validate(product)


@router.put(
    "/products/{product_id}",
    response_model=ProductResponse,
    summary="Atualiza um produto",
)
async def update_product(
    product_id: uuid.UUID,
    payload: ProductUpdate,
    session: DBSession,
    store: CurrentStore,
    user: ManagerUser,
) -> ProductResponse:
    """Atualiza parcialmente um produto."""
    product = await session.get(Product, product_id)
    if product is None or product.store_id != store.id or product.deleted_at is not None:
        raise NotFoundError("Produto", product_id)

    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(product, field, value)

    if "stock_quantity" in data and "stock_status" not in data:
        product.refresh_stock_status()

    await session.flush()
    logger.info("Produto atualizado", sku=product.sku, by=user.email)
    return ProductResponse.model_validate(product)


@router.delete(
    "/products/{product_id}",
    response_model=MessageResponse,
    summary="Remove um produto",
)
async def delete_product(
    product_id: uuid.UUID,
    session: DBSession,
    store: CurrentStore,
    user: ManagerUser,
) -> MessageResponse:
    """Remove logicamente um produto.

    A exclusão é lógica para preservar a integridade dos pedidos que já o
    referenciam.
    """
    product = await session.get(Product, product_id)
    if product is None or product.store_id != store.id:
        raise NotFoundError("Produto", product_id)

    product.soft_delete()
    product.is_active = False
    await session.flush()

    logger.info("Produto removido", sku=product.sku, by=user.email)
    return MessageResponse(message=f"Produto {product.sku} removido")


@router.post(
    "/products/stock",
    response_model=dict,
    summary="Atualiza estoque em lote",
)
async def bulk_update_stock(
    payload: BulkStockUpdate,
    store: CurrentStore,
    catalog: CatalogServiceDep,
    user: ManagerUser,
) -> dict[str, Any]:
    """Atualiza o estoque de vários SKUs de uma vez (integração com ERP)."""
    updated: list[str] = []
    missing: list[str] = []

    for item in payload.items:
        product = await catalog.update_stock(store.id, item.sku, item.quantity)
        (missing if product is None else updated).append(item.sku)

    logger.info(
        "Estoque atualizado em lote",
        store_id=str(store.id),
        updated=len(updated),
        missing=len(missing),
        by=user.email,
    )
    return {"updated": updated, "missing": missing, "total": len(payload.items)}


@router.get("/bestsellers", response_model=list[ProductResponse], summary="Mais vendidos")
async def bestsellers(
    store: CurrentStore,
    catalog: CatalogServiceDep,
    _user: ReadOnlyUser,
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
) -> list[ProductResponse]:
    """Produtos mais vendidos da loja."""
    products = await catalog.get_bestsellers(store.id, limit=limit)
    return [ProductResponse.model_validate(product) for product in products]


@router.get("/new-arrivals", response_model=list[ProductResponse], summary="Lançamentos")
async def new_arrivals(
    store: CurrentStore,
    catalog: CatalogServiceDep,
    _user: ReadOnlyUser,
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
) -> list[ProductResponse]:
    """Produtos recém-cadastrados ou marcados como novidade."""
    products = await catalog.get_new_arrivals(store.id, limit=limit)
    return [ProductResponse.model_validate(product) for product in products]
