"""Modelo de pedido."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel, JSONBType, UUIDType, enum_type
from app.utils.constants import (
    EDITABLE_ORDER_STATUSES,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    ShippingMethod,
)

if TYPE_CHECKING:
    from app.models.customer import Customer
    from app.models.store import Store

#: Transições permitidas no ciclo de vida do pedido.
ORDER_STATUS_FLOW: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.DRAFT: {OrderStatus.RESERVED, OrderStatus.CANCELLED},
    OrderStatus.RESERVED: {OrderStatus.PENDING_PAYMENT, OrderStatus.DRAFT, OrderStatus.CANCELLED},
    OrderStatus.PENDING_PAYMENT: {OrderStatus.PAID, OrderStatus.CANCELLED},
    OrderStatus.PAID: {OrderStatus.PROCESSING, OrderStatus.REFUNDED, OrderStatus.CANCELLED},
    OrderStatus.PROCESSING: {OrderStatus.SHIPPED, OrderStatus.CANCELLED, OrderStatus.REFUNDED},
    OrderStatus.SHIPPED: {OrderStatus.DELIVERED, OrderStatus.REFUNDED},
    OrderStatus.DELIVERED: {OrderStatus.REFUNDED},
    OrderStatus.CANCELLED: set(),
    OrderStatus.REFUNDED: set(),
}


class Order(BaseModel):
    """Pedido gerado a partir de uma conversa.

    Os itens ficam em JSONB com o preço praticado no momento da compra — o
    pedido não pode mudar de valor porque o catálogo mudou depois.
    """

    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("store_id", "order_number", name="uq_orders_store_number"),
        CheckConstraint("total >= 0", name="total_non_negative"),
        Index("ix_orders_store_status", "store_id", "status"),
        Index("ix_orders_store_created", "store_id", "created_at"),
        Index("ix_orders_payment_external", "payment_external_id"),
        Index("ix_orders_tracking", "tracking_code"),
        {"comment": "Pedidos de venda"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )

    order_number: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="Sequencial por loja, iniciando em 1"
    )
    status: Mapped[OrderStatus] = mapped_column(
        enum_type(OrderStatus, "order_status"),
        nullable=False,
        default=OrderStatus.DRAFT,
        index=True,
    )

    # -------------------------------------------------------------- itens
    items: Mapped[dict[str, Any]] = mapped_column(
        JSONBType,
        nullable=False,
        default=list,
        comment="Lista de itens: product_id, name, sku, quantity, unit_price, total, attributes",
    )

    # ------------------------------------------------------------ valores
    subtotal: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0"))
    discount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0"))
    shipping_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0")
    )
    taxes: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0"))
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0"))
    coupon_code: Mapped[str | None] = mapped_column(String(40), nullable=True)

    # --------------------------------------------------------- endereços
    shipping_address: Mapped[dict[str, Any]] = mapped_column(
        JSONBType, nullable=False, default=dict
    )
    billing_address: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)

    # --------------------------------------------------------- pagamento
    payment_method: Mapped[PaymentMethod | None] = mapped_column(
        enum_type(PaymentMethod, "payment_method"), nullable=True
    )
    payment_status: Mapped[PaymentStatus] = mapped_column(
        enum_type(PaymentStatus, "payment_status"), nullable=False, default=PaymentStatus.PENDING
    )
    payment_external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payment_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    payment_qr_code: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="Pix copia-e-cola"
    )
    payment_qr_code_base64: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_barcode: Mapped[str | None] = mapped_column(String(200), nullable=True)
    payment_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # -------------------------------------------------------------- envio
    shipping_method: Mapped[ShippingMethod | None] = mapped_column(
        enum_type(ShippingMethod, "shipping_method"), nullable=True
    )
    shipping_carrier: Mapped[str | None] = mapped_column(String(80), nullable=True)
    tracking_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tracking_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    estimated_delivery_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # ------------------------------------------------------------- extras
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancellation_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    order_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONBType, nullable=False, default=dict
    )

    store: Mapped[Store] = relationship(back_populates="orders", lazy="raise")
    customer: Mapped[Customer] = relationship(back_populates="orders", lazy="selectin")

    # ------------------------------------------------------------ métodos
    @property
    def formatted_number(self) -> str:
        """Número do pedido no formato exibido ao cliente (``#000123``)."""
        return f"#{self.order_number:06d}"

    @property
    def item_list(self) -> list[dict[str, Any]]:
        """Itens do pedido como lista (o JSONB aceita lista na raiz)."""
        return list(self.items) if isinstance(self.items, list) else []

    @property
    def item_count(self) -> int:
        """Quantidade total de unidades no pedido."""
        return sum(int(item.get("quantity", 0)) for item in self.item_list)

    @property
    def is_editable(self) -> bool:
        """Indica se o cliente ainda pode alterar o pedido."""
        return self.status in EDITABLE_ORDER_STATUSES

    @property
    def is_paid(self) -> bool:
        return self.payment_status is PaymentStatus.APPROVED

    @property
    def payment_expired(self) -> bool:
        """Indica se o prazo de pagamento já venceu."""
        if self.payment_expires_at is None or self.is_paid:
            return False
        from datetime import UTC
        from datetime import datetime as dt

        expires = self.payment_expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return dt.now(UTC) > expires

    def can_transition_to(self, status: OrderStatus) -> bool:
        """Verifica se o pedido pode assumir o status informado."""
        if status is self.status:
            return True
        return status in ORDER_STATUS_FLOW.get(self.status, set())

    def recalculate_totals(self) -> Decimal:
        """Recalcula subtotal e total a partir dos itens.

        Returns:
            O novo total do pedido (nunca negativo).
        """
        subtotal = Decimal("0")
        for item in self.item_list:
            unit = Decimal(str(item.get("unit_price", 0)))
            quantity = int(item.get("quantity", 0))
            line_total = (unit * quantity).quantize(Decimal("0.01"))
            item["total"] = float(line_total)
            subtotal += line_total

        self.subtotal = subtotal.quantize(Decimal("0.01"))
        total = self.subtotal - Decimal(self.discount or 0)
        total += Decimal(self.shipping_cost or 0) + Decimal(self.taxes or 0)
        self.total = max(Decimal("0"), total).quantize(Decimal("0.01"))
        return self.total

    def to_context(self) -> dict[str, Any]:
        """Resumo do pedido para o contexto do LLM e para o admin."""
        return {
            "numero": self.formatted_number,
            "status": self.status.value,
            "itens": [
                {
                    "nome": item.get("name"),
                    "quantidade": item.get("quantity"),
                    "preco": item.get("unit_price"),
                }
                for item in self.item_list
            ],
            "subtotal": float(self.subtotal),
            "desconto": float(self.discount),
            "frete": float(self.shipping_cost),
            "total": float(self.total),
            "pagamento": self.payment_method.value if self.payment_method else None,
            "status_pagamento": self.payment_status.value,
            "rastreio": self.tracking_code,
        }
