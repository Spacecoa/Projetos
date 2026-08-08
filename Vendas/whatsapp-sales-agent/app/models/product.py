"""Modelo de produto do catálogo."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    BaseModel,
    JSONBType,
    SoftDeleteMixin,
    StringArray,
    TSVectorType,
    UUIDType,
    enum_type,
)
from app.utils.constants import StockStatus

if TYPE_CHECKING:
    from app.models.store import Store

#: Abaixo deste valor o produto passa a ser sinalizado como "últimas unidades".
LOW_STOCK_THRESHOLD = 5


class Product(BaseModel, SoftDeleteMixin):
    """Item vendável de uma loja.

    O campo ``search_vector`` é mantido por trigger no PostgreSQL (ver migração
    inicial) e alimenta a busca full-text do catálogo.
    """

    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("store_id", "sku", name="uq_products_store_sku"),
        CheckConstraint("sale_price >= 0", name="sale_price_non_negative"),
        CheckConstraint("stock_quantity >= 0", name="stock_non_negative"),
        Index("ix_products_store_category", "store_id", "category"),
        Index("ix_products_store_status", "store_id", "stock_status"),
        Index("ix_products_search_vector", "search_vector", postgresql_using="gin"),
        Index("ix_products_store_flags", "store_id", "is_featured", "is_bestseller", "is_new"),
        {"comment": "Catálogo de produtos por loja"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    # ---------------------------------------------------------- descrição
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    short_description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    category: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    subcategory: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    brand: Mapped[str | None] = mapped_column(String(120), nullable=True)
    tags: Mapped[list[str]] = mapped_column(StringArray, nullable=False, default=list)

    # ------------------------------------------------------------- preços
    base_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    sale_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, index=True)
    cost_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)

    # ------------------------------------------------------------ estoque
    stock_quantity: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    reserved_quantity: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="Unidades reservadas temporariamente em carrinhos abertos",
    )
    stock_status: Mapped[StockStatus] = mapped_column(
        enum_type(StockStatus, "stock_status"), nullable=False, default=StockStatus.IN_STOCK
    )

    # -------------------------------------------------- logística e mídia
    weight_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dimensions: Mapped[dict[str, Any]] = mapped_column(
        JSONBType,
        nullable=False,
        default=lambda: {"length_cm": 0, "width_cm": 0, "height_cm": 0},
    )
    attributes: Mapped[dict[str, Any]] = mapped_column(
        JSONBType,
        nullable=False,
        default=dict,
        comment="Variações e características: cor, tamanho, voltagem, sabor…",
    )
    images: Mapped[dict[str, Any]] = mapped_column(
        JSONBType, nullable=False, default=lambda: {"main": None, "gallery": []}
    )
    video_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # ------------------------------------------------------ merchandising
    is_featured: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_new: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_bestseller: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    rating: Mapped[Decimal] = mapped_column(
        Numeric(3, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    review_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    sales_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    related_product_ids: Mapped[list[str]] = mapped_column(
        StringArray, nullable=False, default=list, comment="IDs para cross-sell"
    )
    upsell_product_ids: Mapped[list[str]] = mapped_column(
        StringArray, nullable=False, default=list, comment="IDs para up-sell"
    )

    search_vector: Mapped[str | None] = mapped_column(TSVectorType, nullable=True)

    store: Mapped[Store] = relationship(back_populates="products", lazy="raise")

    # ------------------------------------------------------------ métodos
    @property
    def available_quantity(self) -> int:
        """Estoque livre = físico menos o que está reservado em carrinhos.

        Trata ``None`` porque a propriedade pode ser lida antes do flush, quando
        os defaults do banco ainda não foram aplicados.
        """
        return max(0, (self.stock_quantity or 0) - (self.reserved_quantity or 0))

    @property
    def is_available(self) -> bool:
        """Produto pode ser vendido agora (inclui pré-venda)."""
        if not self.is_active or self.deleted_at is not None:
            return False
        if self.stock_status is StockStatus.PRE_ORDER:
            return True
        return self.available_quantity > 0

    @property
    def discount_percentage(self) -> int:
        """Desconto sobre o preço base, arredondado para inteiro."""
        if not self.base_price or self.base_price <= 0:
            return 0
        if self.sale_price >= self.base_price:
            return 0
        return int(round((1 - self.sale_price / self.base_price) * 100))

    @property
    def main_image(self) -> str | None:
        """URL da imagem principal, com fallback para a primeira da galeria."""
        images = self.images or {}
        if images.get("main"):
            return str(images["main"])
        gallery = images.get("gallery") or []
        return str(gallery[0]) if gallery else None

    def refresh_stock_status(self) -> StockStatus:
        """Recalcula ``stock_status`` a partir da quantidade disponível.

        Pré-venda é preservada: é uma decisão comercial, não um reflexo do
        estoque.
        """
        if self.stock_status is StockStatus.PRE_ORDER:
            return self.stock_status
        available = self.available_quantity
        if available <= 0:
            self.stock_status = StockStatus.OUT_OF_STOCK
        elif available <= LOW_STOCK_THRESHOLD:
            self.stock_status = StockStatus.LOW_STOCK
        else:
            self.stock_status = StockStatus.IN_STOCK
        return self.stock_status

    def matches_attributes(self, wanted: dict[str, Any] | None) -> bool:
        """Verifica se o produto atende às variações pedidas pelo cliente.

        A comparação é case-insensitive e aceita tanto listas de opções quanto
        valores escalares no campo ``attributes``.
        """
        if not wanted:
            return True
        available = self.attributes or {}
        for key, value in wanted.items():
            if value is None:
                continue
            options = available.get(key)
            if options is None:
                return False
            wanted_value = str(value).strip().lower()
            if isinstance(options, list | tuple | set):
                if wanted_value not in {str(option).strip().lower() for option in options}:
                    return False
            elif str(options).strip().lower() != wanted_value:
                return False
        return True

    def to_context(self) -> dict[str, Any]:
        """Representação compacta do produto para o contexto do LLM."""
        return {
            "id": str(self.id),
            "sku": self.sku,
            "nome": self.name,
            "categoria": self.category,
            "preco": float(self.sale_price),
            "preco_original": float(self.base_price),
            "desconto_pct": self.discount_percentage,
            "estoque": self.stock_status.value,
            "disponivel": self.available_quantity,
            "atributos": self.attributes or {},
            "destaque": self.is_featured,
            "mais_vendido": self.is_bestseller,
            "novidade": self.is_new,
            "avaliacao": float(self.rating),
            "descricao": (self.short_description or self.description or "")[:200],
        }
