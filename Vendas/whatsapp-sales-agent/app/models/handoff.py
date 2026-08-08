"""Modelos de handoff humano e de reserva temporária de estoque."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel, JSONBType, UUIDType, enum_type, utcnow
from app.utils.constants import HandoffPriority, HandoffReason, HandoffStatus


class HandoffRequest(BaseModel):
    """Solicitação de transferência de uma conversa para um atendente humano."""

    __tablename__ = "handoff_requests"
    __table_args__ = (
        Index("ix_handoff_store_status_priority", "store_id", "status", "priority"),
        Index("ix_handoff_conversation", "conversation_id"),
        {"comment": "Fila de atendimento humano"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )

    reason: Mapped[HandoffReason] = mapped_column(
        enum_type(HandoffReason, "handoff_reason"), nullable=False
    )
    reason_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[HandoffPriority] = mapped_column(
        enum_type(HandoffPriority, "handoff_priority"),
        nullable=False,
        default=HandoffPriority.NORMAL,
    )
    status: Mapped[HandoffStatus] = mapped_column(
        enum_type(HandoffStatus, "handoff_status"),
        nullable=False,
        default=HandoffStatus.QUEUED,
        index=True,
    )

    assigned_to_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    conversation_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONBType,
        nullable=False,
        default=dict,
        comment="Estado da conversa no momento do escalonamento",
    )

    #: Ordem de despacho da fila: urgente antes de alta, alta antes de normal.
    PRIORITY_WEIGHT = {
        HandoffPriority.URGENT: 0,
        HandoffPriority.HIGH: 1,
        HandoffPriority.NORMAL: 2,
    }

    @property
    def waiting_seconds(self) -> float:
        """Tempo de espera na fila, em segundos."""
        reference = self.assigned_at or datetime.now(UTC)
        created = self.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        return max(0.0, (reference - created).total_seconds())

    @property
    def waiting_minutes(self) -> int:
        return int(self.waiting_seconds // 60)


class StockReservation(BaseModel):
    """Reserva temporária de estoque enquanto o cliente decide.

    Expira automaticamente; uma task periódica libera as vencidas para que uma
    conversa abandonada não bloqueie o estoque indefinidamente.
    """

    __tablename__ = "stock_reservations"
    __table_args__ = (
        Index("ix_reservations_expires", "expires_at", "released_at"),
        Index("ix_reservations_conversation", "conversation_id"),
        {"comment": "Reservas temporárias de estoque"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=True
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="CASCADE"), nullable=True, index=True
    )

    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)

    @property
    def is_active(self) -> bool:
        """Reserva ainda vigente (não liberada e não expirada)."""
        if self.released_at is not None:
            return False
        expires = self.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return datetime.now(UTC) < expires

    def release(self) -> None:
        """Marca a reserva como liberada."""
        if self.released_at is None:
            self.released_at = utcnow()
