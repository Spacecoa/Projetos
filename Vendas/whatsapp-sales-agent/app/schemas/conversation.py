"""Schemas de conversa, mensagem e handoff."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field

from app.schemas.common import BaseSchema, TimestampedSchema
from app.utils.constants import (
    ConversationState,
    ConversationStatus,
    HandoffPriority,
    HandoffReason,
    HandoffStatus,
    Intent,
    MessageDirection,
    MessageType,
)


class MessageResponse(TimestampedSchema):
    """Mensagem retornada pela API."""

    conversation_id: uuid.UUID
    direction: MessageDirection
    content: str
    message_type: MessageType
    external_id: str | None = None
    detected_intent: Intent | None = None
    sentiment_score: float | None = None
    llm_response_time_ms: int | None = None
    llm_model: str | None = None
    is_from_bot: bool = True


class ConversationResponse(TimestampedSchema):
    """Conversa retornada pela API."""

    store_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    phone: str
    status: ConversationStatus
    current_state: ConversationState
    previous_state: ConversationState | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    message_count: int = 0
    bot_message_count: int = 0
    last_message_at: datetime
    assigned_human_id: uuid.UUID | None = None
    handoff_reason: HandoffReason | None = None
    satisfaction_score: float | None = None
    summary: str | None = None


class ConversationDetailResponse(ConversationResponse):
    """Conversa com histórico de mensagens e dados do cliente."""

    messages: list[MessageResponse] = Field(default_factory=list)
    customer: dict[str, Any] | None = None
    cart_total: float = 0.0


class ConversationListParams(BaseSchema):
    """Filtros da listagem de conversas."""

    status: ConversationStatus | None = None
    state: ConversationState | None = None
    phone: str | None = None
    assigned_to_me: bool = False
    unassigned_only: bool = False
    since: datetime | None = None


class TakeoverRequest(BaseSchema):
    """Assunção manual de uma conversa por um atendente."""

    note: str | None = Field(default=None, max_length=500)


class ReleaseRequest(BaseSchema):
    """Devolução da conversa ao bot ou encerramento."""

    return_to_bot: bool = True
    note: str | None = Field(default=None, max_length=500)


class SendMessageRequest(BaseSchema):
    """Envio manual de mensagem por um atendente."""

    content: str = Field(min_length=1, max_length=4000)


class HandoffRequestResponse(TimestampedSchema):
    """Solicitação de atendimento humano."""

    store_id: uuid.UUID
    conversation_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    reason: HandoffReason
    reason_detail: str | None = None
    priority: HandoffPriority
    status: HandoffStatus
    assigned_to_id: uuid.UUID | None = None
    assigned_at: datetime | None = None
    resolved_at: datetime | None = None
    conversation_snapshot: dict[str, Any] = Field(default_factory=dict)


class HandoffQueueResponse(BaseSchema):
    """Situação completa da fila de atendimento humano."""

    queued: int
    assigned: int
    available_agents: int
    avg_wait_seconds: float
    max_wait_seconds: float
    max_wait_formatted: str
    items: list[dict[str, Any]] = Field(default_factory=list)


class AssignHandoffRequest(BaseSchema):
    """Atribuição de um atendimento a um usuário."""

    user_id: uuid.UUID


class ResolveHandoffRequest(BaseSchema):
    """Encerramento de um atendimento humano."""

    note: str | None = Field(default=None, max_length=1000)
    return_to_bot: bool = True


class WebhookResponse(BaseSchema):
    """Confirmação de recebimento de webhook."""

    received: bool = True
    processed: bool = False
    detail: str | None = None
