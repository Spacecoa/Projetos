"""Transferência de conversas para atendimento humano.

Regras de escalonamento automático implementadas:

* palavras-chave de reclamação ou pedido explícito de atendente;
* comando ``/humano``;
* 3 mensagens seguidas sem entendimento;
* mais de 15 minutos parado no mesmo estado;
* sentimento negativo em 2 mensagens consecutivas;
* limite de mensagens do bot configurado na loja.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.exceptions import NotFoundError
from app.core.logging import logger
from app.models.conversation import Conversation
from app.models.handoff import HandoffRequest
from app.models.message import Message
from app.models.store import Store, User
from app.services.analytics_service import AnalyticsService
from app.services.nlp_utils import analyze_sentiment, needs_human_escalation
from app.utils.constants import (
    HUMAN_COMMAND,
    ConversationState,
    ConversationStatus,
    EventType,
    HandoffPriority,
    HandoffReason,
    HandoffStatus,
    UserRole,
)
from app.utils.formatters import format_duration, format_phone

#: Prioridade atribuída a cada motivo de escalonamento.
_REASON_PRIORITY: dict[HandoffReason, HandoffPriority] = {
    HandoffReason.COMPLAINT: HandoffPriority.URGENT,
    HandoffReason.NEGATIVE_SENTIMENT: HandoffPriority.HIGH,
    HandoffReason.USER_REQUEST: HandoffPriority.HIGH,
    HandoffReason.SYSTEM_ERROR: HandoffPriority.HIGH,
    HandoffReason.NOT_UNDERSTOOD: HandoffPriority.NORMAL,
    HandoffReason.STATE_TIMEOUT: HandoffPriority.NORMAL,
    HandoffReason.MAX_MESSAGES: HandoffPriority.NORMAL,
    HandoffReason.MANUAL_TAKEOVER: HandoffPriority.NORMAL,
}

#: Descrições legíveis para o painel e as notificações.
REASON_LABELS: dict[HandoffReason, str] = {
    HandoffReason.USER_REQUEST: "Cliente pediu atendimento humano",
    HandoffReason.COMPLAINT: "Reclamação detectada",
    HandoffReason.NOT_UNDERSTOOD: "Bot não compreendeu o cliente",
    HandoffReason.STATE_TIMEOUT: "Conversa parada no mesmo estado",
    HandoffReason.NEGATIVE_SENTIMENT: "Cliente demonstrou insatisfação",
    HandoffReason.MAX_MESSAGES: "Limite de mensagens do bot atingido",
    HandoffReason.SYSTEM_ERROR: "Falha técnica durante o atendimento",
    HandoffReason.MANUAL_TAKEOVER: "Assumido manualmente pela equipe",
}


class HumanHandoffService:
    """Gerencia a fila de atendimento humano."""

    def __init__(self, session: AsyncSession, *, analytics: AnalyticsService | None = None) -> None:
        self.session = session
        self.analytics = analytics or AnalyticsService(session)

    # -------------------------------------------------------- escalonamento
    async def auto_escalation_check(
        self,
        conversation: Conversation,
        message_text: str,
        *,
        store: Store | None = None,
        sentiment: float | None = None,
    ) -> HandoffReason | None:
        """Avalia se a conversa deve ser escalada automaticamente.

        Args:
            conversation: Conversa em andamento.
            message_text: Mensagem recém-recebida.
            store: Loja (define o limite de mensagens do bot).
            sentiment: Score já calculado; recalcula se omitido.

        Returns:
            O motivo do escalonamento, ou ``None`` se o bot deve continuar.
        """
        text = message_text or ""

        if HUMAN_COMMAND in text.lower():
            return HandoffReason.USER_REQUEST

        if needs_human_escalation(text):
            score = analyze_sentiment(text) if sentiment is None else sentiment
            return HandoffReason.COMPLAINT if score <= -0.3 else HandoffReason.USER_REQUEST

        score = analyze_sentiment(text) if sentiment is None else sentiment
        if score <= -0.3 and conversation.negative_sentiment_streak >= 1:
            return HandoffReason.NEGATIVE_SENTIMENT

        if conversation.understanding_failures >= settings.max_understanding_failures:
            return HandoffReason.NOT_UNDERSTOOD

        timeout_seconds = settings.state_timeout_minutes * 60
        if conversation.seconds_in_state() > timeout_seconds and conversation.current_state not in {
            ConversationState.GREETING,
            ConversationState.ORDER_CONFIRMED,
            ConversationState.POST_SALE,
        }:
            return HandoffReason.STATE_TIMEOUT

        limit = (
            store.max_bot_messages_before_human
            if store is not None
            else settings.max_bot_messages_before_human
        )
        if conversation.bot_message_count >= limit:
            return HandoffReason.MAX_MESSAGES

        return None

    async def request_handoff(
        self,
        conversation: Conversation,
        *,
        reason: HandoffReason,
        detail: str | None = None,
        priority: HandoffPriority | None = None,
    ) -> HandoffRequest:
        """Coloca a conversa na fila de atendimento humano e pausa o bot.

        Chamadas repetidas para a mesma conversa reaproveitam a solicitação
        existente — reclamar duas vezes não deve gerar dois tickets.

        Returns:
            A :class:`HandoffRequest` ativa da conversa.
        """
        existing = await self._active_request(conversation.id)
        if existing is not None:
            logger.info(
                "Handoff já existente para a conversa",
                conversation_id=str(conversation.id),
                handoff_id=str(existing.id),
            )
            return existing

        resolved_priority = priority or _REASON_PRIORITY.get(reason, HandoffPriority.NORMAL)

        request = HandoffRequest(
            store_id=conversation.store_id,
            conversation_id=conversation.id,
            customer_id=conversation.customer_id,
            reason=reason,
            reason_detail=detail or REASON_LABELS.get(reason),
            priority=resolved_priority,
            status=HandoffStatus.QUEUED,
            conversation_snapshot=conversation.to_context(),
        )
        self.session.add(request)

        conversation.transition_to(ConversationState.HUMAN_HANDOFF)
        conversation.status = ConversationStatus.WAITING_HUMAN
        conversation.handoff_reason = reason
        conversation.handoff_at = datetime.now(UTC)

        await self.session.flush()

        await self.analytics.track_event(
            store_id=conversation.store_id,
            event_type=EventType.HUMAN_HANDOFF,
            conversation_id=conversation.id,
            customer_id=conversation.customer_id,
            metadata={"reason": reason.value, "priority": resolved_priority.value},
        )

        logger.warning(
            "Conversa escalada para humano",
            conversation_id=str(conversation.id),
            reason=reason.value,
            priority=resolved_priority.value,
            phone=conversation.phone,
        )
        return request

    async def notify_team(
        self, request: HandoffRequest, *, conversation: Conversation, store: Store
    ) -> dict[str, Any]:
        """Enfileira as notificações da equipe (WhatsApp e e-mail).

        O disparo real acontece nas tasks do Celery para não bloquear o
        webhook. Se o broker estiver fora, a solicitação continua visível no
        painel — a fila é a fonte de verdade, a notificação é conveniência.
        """
        payload = {
            "handoff_id": str(request.id),
            "conversation_id": str(conversation.id),
            "store_name": store.name,
            "customer_phone": format_phone(conversation.phone),
            "reason": REASON_LABELS.get(request.reason, request.reason.value),
            "priority": request.priority.value,
            "state": conversation.current_state.value,
            "cart_total": float(conversation.cart_total),
            "messages": conversation.message_count,
        }

        try:
            from app.tasks.celery_tasks import notify_handoff_task

            notify_handoff_task.delay(payload)
            payload["queued"] = True
        except Exception as exc:  # noqa: BLE001 - broker indisponível
            logger.error(
                "Falha ao enfileirar notificação de handoff",
                handoff_id=str(request.id),
                error=str(exc),
            )
            payload["queued"] = False

        return payload

    # ----------------------------------------------------------------- fila
    async def get_queue_status(
        self, store_id: uuid.UUID, *, include_assigned: bool = True
    ) -> dict[str, Any]:
        """Situação da fila de atendimento humano da loja."""
        statuses = [HandoffStatus.QUEUED]
        if include_assigned:
            statuses.append(HandoffStatus.ASSIGNED)

        result = await self.session.execute(
            select(HandoffRequest)
            .where(HandoffRequest.store_id == store_id, HandoffRequest.status.in_(statuses))
            .order_by(HandoffRequest.created_at.asc())
        )
        requests = list(result.scalars().all())
        requests.sort(
            key=lambda item: (
                HandoffRequest.PRIORITY_WEIGHT.get(item.priority, 9),
                item.created_at,
            )
        )

        queued = [item for item in requests if item.status is HandoffStatus.QUEUED]
        waits = [item.waiting_seconds for item in queued]

        available_agents = (
            await self.session.execute(
                select(func.count(User.id)).where(
                    User.store_id == store_id,
                    User.is_active.is_(True),
                    User.is_available.is_(True),
                    User.role.in_([UserRole.ADMIN, UserRole.MANAGER, UserRole.ATTENDANT]),
                )
            )
        ).scalar_one()

        return {
            "queued": len(queued),
            "assigned": len(requests) - len(queued),
            "available_agents": int(available_agents),
            "avg_wait_seconds": round(sum(waits) / len(waits), 1) if waits else 0.0,
            "max_wait_seconds": round(max(waits), 1) if waits else 0.0,
            "max_wait_formatted": format_duration(max(waits) if waits else 0),
            "items": [
                {
                    "id": str(item.id),
                    "conversation_id": str(item.conversation_id),
                    "reason": item.reason.value,
                    "reason_label": REASON_LABELS.get(item.reason, item.reason.value),
                    "priority": item.priority.value,
                    "status": item.status.value,
                    "waiting_seconds": round(item.waiting_seconds, 1),
                    "waiting_formatted": format_duration(item.waiting_seconds),
                    "assigned_to": str(item.assigned_to_id) if item.assigned_to_id else None,
                    "created_at": item.created_at.isoformat(),
                    "snapshot": item.conversation_snapshot,
                }
                for item in requests
            ],
        }

    async def assign_human(
        self, handoff_id: uuid.UUID, user_id: uuid.UUID, *, store_id: uuid.UUID
    ) -> HandoffRequest:
        """Atribui uma solicitação da fila a um atendente.

        Raises:
            NotFoundError: Solicitação ou usuário inexistente na loja.
        """
        request = await self._get_request(handoff_id, store_id)

        user = await self.session.get(User, user_id)
        if user is None or user.store_id != store_id:
            raise NotFoundError("Usuário", user_id)

        request.assigned_to_id = user_id
        request.assigned_at = datetime.now(UTC)
        request.status = HandoffStatus.ASSIGNED

        conversation = await self.session.get(Conversation, request.conversation_id)
        if conversation is not None:
            conversation.assigned_human_id = user_id

        await self.session.flush()
        logger.info(
            "Atendimento atribuído",
            handoff_id=str(handoff_id),
            user=user.email,
            waited=format_duration(request.waiting_seconds),
        )
        return request

    async def resolve_handoff(
        self,
        handoff_id: uuid.UUID,
        *,
        store_id: uuid.UUID,
        note: str | None = None,
        return_to_bot: bool = True,
    ) -> HandoffRequest:
        """Encerra o atendimento humano e opcionalmente devolve ao bot.

        Args:
            handoff_id: Solicitação a encerrar.
            store_id: Loja (isolamento multi-tenant).
            note: Observação do atendente.
            return_to_bot: Se ``True``, o bot volta a responder (``/voltar``).
        """
        request = await self._get_request(handoff_id, store_id)

        request.status = HandoffStatus.RESOLVED
        request.resolved_at = datetime.now(UTC)
        request.resolution_note = note

        conversation = await self.session.get(Conversation, request.conversation_id)
        if conversation is not None and return_to_bot:
            conversation.transition_to(ConversationState.GREETING)
            conversation.status = ConversationStatus.ACTIVE
            conversation.assigned_human_id = None
            conversation.handoff_reason = None
            conversation.bot_message_count = 0
            conversation.update_context(understanding_failures=0, negative_sentiment_streak=0)
        elif conversation is not None:
            conversation.status = ConversationStatus.CLOSED
            conversation.closed_at = datetime.now(UTC)

        await self.session.flush()
        logger.info(
            "Atendimento humano encerrado",
            handoff_id=str(handoff_id),
            return_to_bot=return_to_bot,
        )
        return request

    async def takeover(self, conversation: Conversation, user_id: uuid.UUID) -> HandoffRequest:
        """Um atendente assume a conversa por iniciativa própria."""
        request = await self.request_handoff(conversation, reason=HandoffReason.MANUAL_TAKEOVER)
        return await self.assign_human(request.id, user_id, store_id=conversation.store_id)

    async def get_conversation_transcript(
        self, conversation_id: uuid.UUID, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Histórico da conversa para o atendente que assumir o atendimento."""
        result = await self.session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
        messages = list(reversed(result.scalars().all()))
        return [
            {
                "direction": message.direction.value,
                "content": message.content,
                "created_at": message.created_at.isoformat(),
                "intent": message.detected_intent.value if message.detected_intent else None,
                "sentiment": message.sentiment_score,
                "from_bot": message.is_from_bot,
            }
            for message in messages
        ]

    # ---------------------------------------------------------- auxiliares
    async def _active_request(self, conversation_id: uuid.UUID) -> HandoffRequest | None:
        """Solicitação ainda aberta de uma conversa, se houver."""
        result = await self.session.execute(
            select(HandoffRequest)
            .where(
                HandoffRequest.conversation_id == conversation_id,
                HandoffRequest.status.in_([HandoffStatus.QUEUED, HandoffStatus.ASSIGNED]),
            )
            .order_by(HandoffRequest.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def _get_request(self, handoff_id: uuid.UUID, store_id: uuid.UUID) -> HandoffRequest:
        """Carrega uma solicitação garantindo o isolamento por loja."""
        result = await self.session.execute(
            select(HandoffRequest).where(
                HandoffRequest.id == handoff_id, HandoffRequest.store_id == store_id
            )
        )
        request = result.scalar_one_or_none()
        if request is None:
            raise NotFoundError("Solicitação de atendimento", handoff_id)
        return request

    @staticmethod
    def build_handoff_message(reason: HandoffReason, *, agent_name: str = "nossa equipe") -> str:
        """Mensagem enviada ao cliente no momento do escalonamento."""
        if reason is HandoffReason.COMPLAINT:
            return (
                "Sinto muito pelo transtorno. 😔 Já estou chamando "
                f"{agent_name} para resolver isso com você agora mesmo."
            )
        if reason is HandoffReason.USER_REQUEST:
            return f"Claro! Já chamei {agent_name}. Em instantes alguém te responde por aqui. 😊"
        if reason is HandoffReason.NOT_UNDERSTOOD:
            return (
                "Acho que não entendi direito o que você precisa. 😅 "
                f"Vou passar para {agent_name} te ajudar melhor."
            )
        return f"Vou chamar {agent_name} para continuar seu atendimento. Um instantinho! 😊"

    @staticmethod
    def build_team_notification(payload: dict[str, Any]) -> str:
        """Mensagem enviada à equipe avisando de um novo atendimento na fila."""
        emoji = {"urgent": "🚨", "high": "⚠️", "normal": "🔔"}.get(
            payload.get("priority", "normal"), "🔔"
        )
        return (
            f"{emoji} *Novo atendimento na fila*\n\n"
            f"Loja: {payload.get('store_name')}\n"
            f"Cliente: {payload.get('customer_phone')}\n"
            f"Motivo: {payload.get('reason')}\n"
            f"Prioridade: {payload.get('priority')}\n"
            f"Etapa: {payload.get('state')}\n"
            f"Carrinho: R$ {payload.get('cart_total', 0):.2f}\n\n"
            f"Acesse o painel para assumir."
        )
