"""Schemas de produto."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from pydantic import Field, computed_field, field_validator, model_validator

from app.schemas.common import BaseSchema, TimestampedSchema
from app.utils.constants import StockStatus


class ProductBase(BaseSchema):
    """Campos editáveis de um produto."""

    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=2, max_length=300)
    description: str | None = None
    short_description: str | None = Field(default=None, max_length=500)
    category: str = Field(min_length=1, max_length=120)
    subcategory: str | None = Field(default=None, max_length=120)
    brand: str | None = Field(default=None, max_length=120)
    tags: list[str] = Field(default_factory=list)

    base_price: Decimal = Field(gt=0, decimal_places=2)
    sale_price: Decimal = Field(gt=0, decimal_places=2)
    cost_price: Decimal | None = Field(default=None, ge=0, decimal_places=2)

    stock_quantity: int = Field(default=0, ge=0)
    stock_status: StockStatus = StockStatus.IN_STOCK

    weight_grams: int | None = Field(default=None, ge=0)
    dimensions: dict[str, Any] = Field(
        default_factory=lambda: {"length_cm": 0, "width_cm": 0, "height_cm": 0}
    )
    attributes: dict[str, Any] = Field(default_factory=dict)
    images: dict[str, Any] = Field(default_factory=lambda: {"main": None, "gallery": []})
    video_url: str | None = Field(default=None, max_length=500)

    is_featured: bool = False
    is_new: bool = False
    is_bestseller: bool = False
    is_active: bool = True
    rating: Decimal = Field(default=Decimal("0.00"), ge=0, le=5)

    related_product_ids: list[str] = Field(default_factory=list)
    upsell_product_ids: list[str] = Field(default_factory=list)

    @field_validator("sku")
    @classmethod
    def _normalize_sku(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: list[str]) -> list[str]:
        return [tag.strip().lower() for tag in value if tag and tag.strip()][:20]

    @model_validator(mode="after")
    def _validate_prices(self) -> ProductBase:
        """O preço de venda não pode ultrapassar o preço base (de tabela)."""
        if self.sale_price > self.base_price:
            raise ValueError("sale_price não pode ser maior que base_price")
        return self


class ProductCreate(ProductBase):
    """Criação de produto."""


class ProductUpdate(BaseSchema):
    """Atualização parcial de produto."""

    sku: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, min_length=2, max_length=300)
    description: str | None = None
    short_description: str | None = Field(default=None, max_length=500)
    category: str | None = Field(default=None, max_length=120)
    subcategory: str | None = Field(default=None, max_length=120)
    brand: str | None = Field(default=None, max_length=120)
    tags: list[str] | None = None
    base_price: Decimal | None = Field(default=None, gt=0)
    sale_price: Decimal | None = Field(default=None, gt=0)
    cost_price: Decimal | None = Field(default=None, ge=0)
    stock_quantity: int | None = Field(default=None, ge=0)
    stock_status: StockStatus | None = None
    weight_grams: int | None = Field(default=None, ge=0)
    dimensions: dict[str, Any] | None = None
    attributes: dict[str, Any] | None = None
    images: dict[str, Any] | None = None
    video_url: str | None = None
    is_featured: bool | None = None
    is_new: bool | None = None
    is_bestseller: bool | None = None
    is_active: bool | None = None
    rating: Decimal | None = Field(default=None, ge=0, le=5)
    related_product_ids: list[str] | None = None
    upsell_product_ids: list[str] | None = None


class ProductResponse(ProductBase, TimestampedSchema):
    """Produto retornado pela API."""

    store_id: uuid.UUID
    reserved_quantity: int = 0
    review_count: int = 0
    sales_count: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def available_quantity(self) -> int:
        """Estoque livre para venda."""
        return max(0, self.stock_quantity - self.reserved_quantity)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def discount_percentage(self) -> int:
        """Percentual de desconto sobre o preço base."""
        if self.base_price <= 0 or self.sale_price >= self.base_price:
            return 0
        return int(round((1 - self.sale_price / self.base_price) * 100))


class ProductSearchParams(BaseSchema):
    """Filtros aceitos na busca de produtos."""

    q: str | None = Field(default=None, description="Busca full-text")
    category: str | None = None
    subcategory: str | None = None
    tags: list[str] | None = None
    min_price: Decimal | None = Field(default=None, ge=0)
    max_price: Decimal | None = Field(default=None, ge=0)
    in_stock_only: bool = True
    attributes: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_range(self) -> ProductSearchParams:
        if (
            self.min_price is not None
            and self.max_price is not None
            and self.min_price > self.max_price
        ):
            raise ValueError("min_price não pode ser maior que max_price")
        return self


class StockUpdateRequest(BaseSchema):
    """Atualização direta de estoque (integração com ERP)."""

    sku: str
    quantity: int = Field(ge=0)


class BulkStockUpdate(BaseSchema):
    """Lote de atualizações de estoque."""

    items: list[StockUpdateRequest] = Field(min_length=1, max_length=1000)
