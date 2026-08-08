"""Modelo de mensagem trocada em uma conversa."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel, JSONBType, UUIDType, enum_type
from app.utils.constants import Intent, MessageDirection, MessageType

if TYPE_CHECKING:
    from app.models.conversation import Conversation


class Message(BaseModel):
    """Uma mensagem individual (recebida ou enviada).

    Guarda também os metadados de processamento — intenção detectada,
    sentimento e latência do LLM — que alimentam os relatórios de performance
    do agente.
    """

    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
        Index("ix_messages_external_id", "external_id"),
        {"comment": "Histórico de mensagens das conversas"},
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("stores.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Desnormalizado para permitir consultas analíticas por loja",
    )

    direction: Mapped[MessageDirection] = mapped_column(
        enum_type(MessageDirection, "message_direction"), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    message_type: Mapped[MessageType] = mapped_column(
        enum_type(MessageType, "message_type"), nullable=False, default=MessageType.TEXT
    )
    external_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="ID da mensagem no provedor (idempotência)"
    )
    message_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONBType, nullable=False, default=dict
    )

    detected_intent: Mapped[Intent | None] = mapped_column(
        enum_type(Intent, "message_intent"), nullable=True, index=True
    )
    sentiment_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="-1 (muito negativo) a 1 (muito positivo)"
    )
    llm_response_time_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    llm_tokens_used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_from_bot: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
        comment="False quando enviada manualmente por um atendente humano",
    )
    delivery_status: Mapped[str | None] = mapped_column(String(32), nullable=True)

    conversation: Mapped[Conversation] = relationship(back_populates="messages", lazy="raise")

    @property
    def is_inbound(self) -> bool:
        return self.direction is MessageDirection.INBOUND

    @property
    def role(self) -> str:
        """Papel equivalente no formato de chat do LLM."""
        return "user" if self.is_inbound else "assistant"

    def to_llm_message(self) -> dict[str, str]:
        """Converte a mensagem para o formato aceito pela API de chat."""
        return {"role": self.role, "content": self.content}

    def to_dict(self, *, exclude: set[str] | None = None) -> dict[str, Any]:
        data = super().to_dict(exclude=exclude)
        # A coluna se chama "metadata" no banco, mas o atributo é message_metadata.
        data.setdefault("metadata", self.message_metadata)
        return data
