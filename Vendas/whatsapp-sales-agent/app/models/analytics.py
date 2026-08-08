"""Modelo de eventos analíticos e agregados diários."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel, JSONBType, UUIDType, enum_type
from app.utils.constants import EventType

if TYPE_CHECKING:  # pragma: no cover
    pass


class AnalyticsEvent(BaseModel):
    """Evento bruto de comportamento, gravado em tempo real.

    Todas as chaves estrangeiras são ``SET NULL`` para que a remoção de um
    produto ou cliente (LGPD) não apague o histórico agregado.
    """

    __tablename__ = "analytics_events"
    __table_args__ = (
        Index("ix_analytics_store_type_created", "store_id", "event_type", "created_at"),
        Index("ix_analytics_conversation", "conversation_id", "created_at"),
        {"comment": "Eventos brutos usados nos relatórios e no funil"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[EventType] = mapped_column(
        enum_type(EventType, "analytics_event_type"), nullable=False, index=True
    )

    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )

    value: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 2), nullable=True, comment="Valor monetário associado ao evento"
    )
    event_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONBType, nullable=False, default=dict
    )


class DailyMetric(BaseModel):
    """Agregado diário por loja, materializado por uma task do Celery.

    Consultar agregados evita varrer ``analytics_events`` a cada abertura do
    dashboard.
    """

    __tablename__ = "daily_metrics"
    __table_args__ = (
        UniqueConstraint("store_id", "metric_date", name="uq_daily_metrics_store_date"),
        Index("ix_daily_metrics_store_date", "store_id", "metric_date"),
        {"comment": "Métricas diárias consolidadas por loja"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    metric_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)

    conversations_started: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    messages_received: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    messages_sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    orders_placed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    orders_paid: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    revenue: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    handoffs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avg_response_time_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    breakdown: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)


class Coupon(BaseModel):
    """Cupom de desconto aplicável a um pedido."""

    __tablename__ = "coupons"
    __table_args__ = (
        UniqueConstraint("store_id", "code", name="uq_coupons_store_code"),
        {"comment": "Cupons de desconto por loja"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(String(300), nullable=True)

    discount_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="percentage", comment="percentage | fixed"
    )
    discount_value: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    min_order_value: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0")
    )
    max_discount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)

    usage_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usage_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    valid_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    def is_valid_on(self, reference: date) -> tuple[bool, str]:
        """Valida o cupom para uma data.

        Returns:
            Tupla ``(válido, motivo)``; o motivo fica vazio quando válido.
        """
        if not self.is_active:
            return False, "Cupom desativado"
        if self.valid_from and reference < self.valid_from:
            return False, "Cupom ainda não está válido"
        if self.valid_until and reference > self.valid_until:
            return False, "Cupom expirado"
        if self.usage_limit is not None and self.usage_count >= self.usage_limit:
            return False, "Cupom esgotado"
        return True, ""

    def compute_discount(self, subtotal: Decimal) -> Decimal:
        """Calcula o desconto para um subtotal, respeitando mínimo e teto."""
        if subtotal < self.min_order_value:
            return Decimal("0")
        if self.discount_type == "fixed":
            discount = self.discount_value
        else:
            discount = subtotal * (self.discount_value / Decimal("100"))
        if self.max_discount is not None:
            discount = min(discount, self.max_discount)
        return min(discount, subtotal).quantize(Decimal("0.01"))
