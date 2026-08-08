"""Modelo de conversa — estado da FSM, carrinho e contexto do atendimento."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel, JSONBType, UUIDType, enum_type, utcnow
from app.utils.constants import ConversationState, ConversationStatus, HandoffReason

if TYPE_CHECKING:
    from app.models.customer import Customer
    from app.models.message import Message
    from app.models.store import Store


def empty_context() -> dict[str, Any]:
    """Contexto inicial de uma conversa nova."""
    return {
        "cart": {"items": [], "subtotal": 0.0},
        "last_intent": None,
        "understanding_failures": 0,
        "negative_sentiment_streak": 0,
        "shown_product_ids": [],
        "pending_questions": [],
        "shipping": None,
        "notes": [],
    }


class Conversation(BaseModel):
    """Sessão de atendimento entre um cliente e o agente.

    O carrinho vive em ``context['cart']`` para que o processo permaneça
    stateless: qualquer réplica consegue continuar o atendimento lendo o estado
    do banco.
    """

    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_store_status", "store_id", "status"),
        Index("ix_conversations_store_phone", "store_id", "phone"),
        Index("ix_conversations_state_activity", "current_state", "last_message_at"),
        {"comment": "Conversas de WhatsApp e seu estado na FSM"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)

    status: Mapped[ConversationStatus] = mapped_column(
        enum_type(ConversationStatus, "conversation_status"),
        nullable=False,
        default=ConversationStatus.ACTIVE,
    )
    current_state: Mapped[ConversationState] = mapped_column(
        enum_type(ConversationState, "conversation_state"),
        nullable=False,
        default=ConversationState.GREETING,
    )
    previous_state: Mapped[ConversationState | None] = mapped_column(
        enum_type(ConversationState, "conversation_state"), nullable=True
    )
    state_entered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    context: Mapped[dict[str, Any]] = mapped_column(
        JSONBType, nullable=False, default=empty_context
    )
    message_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    bot_message_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_message_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    assigned_human_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    handoff_reason: Mapped[HandoffReason | None] = mapped_column(
        enum_type(HandoffReason, "handoff_reason"), nullable=True
    )
    handoff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    satisfaction_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="Nota de 1 a 5 informada pelo cliente"
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    store: Mapped[Store] = relationship(back_populates="conversations", lazy="raise")
    customer: Mapped[Customer | None] = relationship(
        back_populates="conversations", lazy="selectin"
    )
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        lazy="raise",
        order_by="Message.created_at",
    )

    # --------------------------------------------------------- carrinho
    @property
    def cart(self) -> dict[str, Any]:
        """Carrinho corrente (sempre um dicionário válido)."""
        cart = (self.context or {}).get("cart")
        if not isinstance(cart, dict):
            return {"items": [], "subtotal": 0.0}
        cart.setdefault("items", [])
        cart.setdefault("subtotal", 0.0)
        return cart

    @property
    def cart_items(self) -> list[dict[str, Any]]:
        """Itens do carrinho."""
        return list(self.cart.get("items") or [])

    @property
    def cart_total(self) -> Decimal:
        """Soma dos itens do carrinho."""
        total = Decimal("0")
        for item in self.cart_items:
            total += Decimal(str(item.get("unit_price", 0))) * int(item.get("quantity", 0))
        return total

    @property
    def cart_is_empty(self) -> bool:
        return not self.cart_items

    def update_context(self, **values: Any) -> dict[str, Any]:
        """Atualiza chaves do contexto reatribuindo o dicionário.

        O JSONB só é marcado como sujo quando o atributo é reatribuído; mutar
        o dicionário no lugar não gera UPDATE.
        """
        context = dict(self.context or empty_context())
        context.update(values)
        self.context = context
        return context

    def set_cart(self, items: list[dict[str, Any]]) -> None:
        """Substitui os itens do carrinho e recalcula o subtotal."""
        subtotal = sum(
            float(item.get("unit_price", 0)) * int(item.get("quantity", 0)) for item in items
        )
        self.update_context(cart={"items": items, "subtotal": round(subtotal, 2)})

    def clear_cart(self) -> None:
        """Esvazia o carrinho."""
        self.set_cart([])

    # ------------------------------------------------------------ estado
    def transition_to(self, state: ConversationState) -> None:
        """Move a conversa para um novo estado registrando o anterior.

        A validação da transição é responsabilidade do
        :class:`~app.services.conversation_service.ConversationService`; aqui
        apenas o estado é persistido.
        """
        if state is not self.current_state:
            self.previous_state = self.current_state
            self.current_state = state
            self.state_entered_at = utcnow()

    def seconds_in_state(self, now: datetime | None = None) -> float:
        """Tempo em segundos desde a entrada no estado atual."""
        reference = now or utcnow()
        entered = self.state_entered_at
        if entered.tzinfo is None:
            from datetime import UTC

            entered = entered.replace(tzinfo=UTC)
        return (reference - entered).total_seconds()

    @property
    def is_bot_active(self) -> bool:
        """Indica se o bot deve responder nesta conversa."""
        return (
            self.status is ConversationStatus.ACTIVE
            and self.current_state is not ConversationState.HUMAN_HANDOFF
        )

    @property
    def understanding_failures(self) -> int:
        """Quantas vezes seguidas o agente não entendeu o cliente."""
        return int((self.context or {}).get("understanding_failures", 0))

    @property
    def negative_sentiment_streak(self) -> int:
        """Mensagens negativas consecutivas do cliente."""
        return int((self.context or {}).get("negative_sentiment_streak", 0))

    def to_context(self) -> dict[str, Any]:
        """Resumo do estado da conversa para o prompt do LLM."""
        return {
            "estado": self.current_state.value,
            "estado_anterior": self.previous_state.value if self.previous_state else None,
            "mensagens_trocadas": self.message_count,
            "carrinho": {
                "itens": [
                    {
                        "nome": item.get("name"),
                        "quantidade": item.get("quantity"),
                        "preco_unitario": item.get("unit_price"),
                        "atributos": item.get("attributes", {}),
                    }
                    for item in self.cart_items
                ],
                "subtotal": float(self.cart_total),
            },
            "ultima_intencao": (self.context or {}).get("last_intent"),
            "produtos_ja_mostrados": (self.context or {}).get("shown_product_ids", []),
        }
