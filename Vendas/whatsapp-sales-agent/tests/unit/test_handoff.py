"""Testes das regras de escalonamento para atendimento humano."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.services.human_handoff_service import HumanHandoffService
from app.utils.constants import (
    ConversationState,
    ConversationStatus,
    HandoffPriority,
    HandoffReason,
    HandoffStatus,
)

pytestmark = pytest.mark.unit


class TestAutoEscalation:
    """Gatilhos automáticos de escalonamento."""

    async def test_comando_humano(self, db_session, conversation, store) -> None:
        service = HumanHandoffService(db_session)

        reason = await service.auto_escalation_check(conversation, "/humano", store=store)

        assert reason is HandoffReason.USER_REQUEST

    async def test_pedido_explicito_de_atendente(self, db_session, conversation, store) -> None:
        service = HumanHandoffService(db_session)

        reason = await service.auto_escalation_check(
            conversation, "quero falar com atendente", store=store
        )

        assert reason is HandoffReason.USER_REQUEST

    async def test_reclamacao_com_sentimento_negativo(
        self, db_session, conversation, store
    ) -> None:
        service = HumanHandoffService(db_session)

        reason = await service.auto_escalation_check(
            conversation, "que absurdo, o produto veio com defeito, péssimo!", store=store
        )

        assert reason is HandoffReason.COMPLAINT

    async def test_tres_falhas_de_entendimento(self, db_session, conversation, store) -> None:
        service = HumanHandoffService(db_session)
        conversation.update_context(understanding_failures=3)

        reason = await service.auto_escalation_check(conversation, "hmm", store=store)

        assert reason is HandoffReason.NOT_UNDERSTOOD

    async def test_duas_mensagens_negativas_seguidas(self, db_session, conversation, store) -> None:
        service = HumanHandoffService(db_session)
        conversation.update_context(negative_sentiment_streak=1)

        reason = await service.auto_escalation_check(
            conversation, "isso está muito ruim, decepcionado", store=store
        )

        assert reason is HandoffReason.NEGATIVE_SENTIMENT

    async def test_timeout_no_mesmo_estado(self, db_session, conversation, store) -> None:
        service = HumanHandoffService(db_session)
        conversation.transition_to(ConversationState.NEED_IDENTIFICATION)
        conversation.transition_to(ConversationState.PRESENTING_OPTIONS)
        conversation.transition_to(ConversationState.CART_REVIEW)
        conversation.state_entered_at = datetime.now(UTC) - timedelta(minutes=20)

        reason = await service.auto_escalation_check(conversation, "ok", store=store)

        assert reason is HandoffReason.STATE_TIMEOUT

    async def test_saudacao_nao_sofre_timeout(self, db_session, conversation, store) -> None:
        """Cliente parado na saudação não precisa de atendente."""
        service = HumanHandoffService(db_session)
        conversation.state_entered_at = datetime.now(UTC) - timedelta(hours=2)

        reason = await service.auto_escalation_check(conversation, "oi", store=store)

        assert reason is None

    async def test_limite_de_mensagens_do_bot(self, db_session, conversation, store) -> None:
        service = HumanHandoffService(db_session)
        conversation.bot_message_count = store.max_bot_messages_before_human

        reason = await service.auto_escalation_check(conversation, "ok", store=store)

        assert reason is HandoffReason.MAX_MESSAGES

    async def test_conversa_normal_nao_escala(self, db_session, conversation, store) -> None:
        service = HumanHandoffService(db_session)

        reason = await service.auto_escalation_check(
            conversation, "quero comprar uma camiseta preta", store=store
        )

        assert reason is None


class TestHandoffLifecycle:
    """Criação, atribuição e encerramento das solicitações."""

    async def test_solicitacao_pausa_o_bot(self, db_session, conversation) -> None:
        service = HumanHandoffService(db_session)

        request = await service.request_handoff(conversation, reason=HandoffReason.USER_REQUEST)

        assert request.status is HandoffStatus.QUEUED
        assert conversation.current_state is ConversationState.HUMAN_HANDOFF
        assert conversation.status is ConversationStatus.WAITING_HUMAN
        assert conversation.is_bot_active is False

    async def test_solicitacao_duplicada_e_reaproveitada(self, db_session, conversation) -> None:
        """Reclamar duas vezes não pode gerar dois tickets."""
        service = HumanHandoffService(db_session)

        primeira = await service.request_handoff(conversation, reason=HandoffReason.COMPLAINT)
        segunda = await service.request_handoff(conversation, reason=HandoffReason.USER_REQUEST)

        assert primeira.id == segunda.id

    @pytest.mark.parametrize(
        ("motivo", "prioridade"),
        [
            (HandoffReason.COMPLAINT, HandoffPriority.URGENT),
            (HandoffReason.NEGATIVE_SENTIMENT, HandoffPriority.HIGH),
            (HandoffReason.USER_REQUEST, HandoffPriority.HIGH),
            (HandoffReason.NOT_UNDERSTOOD, HandoffPriority.NORMAL),
            (HandoffReason.STATE_TIMEOUT, HandoffPriority.NORMAL),
        ],
    )
    async def test_prioridade_por_motivo(
        self, db_session, conversation, motivo, prioridade
    ) -> None:
        service = HumanHandoffService(db_session)

        request = await service.request_handoff(conversation, reason=motivo)

        assert request.priority is prioridade

    async def test_snapshot_preserva_o_contexto(self, db_session, conversation_with_cart) -> None:
        service = HumanHandoffService(db_session)

        request = await service.request_handoff(
            conversation_with_cart, reason=HandoffReason.COMPLAINT
        )

        assert request.conversation_snapshot["estado"] == "cart_review"
        assert request.conversation_snapshot["carrinho"]["subtotal"] > 0

    async def test_atribuicao_a_atendente(
        self, db_session, conversation, store, attendant_user
    ) -> None:
        service = HumanHandoffService(db_session)
        request = await service.request_handoff(conversation, reason=HandoffReason.USER_REQUEST)

        assigned = await service.assign_human(request.id, attendant_user.id, store_id=store.id)

        assert assigned.status is HandoffStatus.ASSIGNED
        assert assigned.assigned_to_id == attendant_user.id
        assert conversation.assigned_human_id == attendant_user.id

    async def test_encerramento_devolve_ao_bot(self, db_session, conversation, store) -> None:
        service = HumanHandoffService(db_session)
        conversation.bot_message_count = 30
        conversation.update_context(understanding_failures=3)
        request = await service.request_handoff(conversation, reason=HandoffReason.NOT_UNDERSTOOD)

        await service.resolve_handoff(
            request.id, store_id=store.id, note="Resolvido", return_to_bot=True
        )

        assert request.status is HandoffStatus.RESOLVED
        assert conversation.current_state is ConversationState.GREETING
        assert conversation.status is ConversationStatus.ACTIVE
        assert conversation.bot_message_count == 0
        assert conversation.understanding_failures == 0

    async def test_encerramento_sem_retorno_fecha_a_conversa(
        self, db_session, conversation, store
    ) -> None:
        service = HumanHandoffService(db_session)
        request = await service.request_handoff(conversation, reason=HandoffReason.USER_REQUEST)

        await service.resolve_handoff(request.id, store_id=store.id, return_to_bot=False)

        assert conversation.status is ConversationStatus.CLOSED
        assert conversation.closed_at is not None

    async def test_takeover_manual(self, db_session, conversation, attendant_user) -> None:
        service = HumanHandoffService(db_session)

        request = await service.takeover(conversation, attendant_user.id)

        assert request.reason is HandoffReason.MANUAL_TAKEOVER
        assert request.status is HandoffStatus.ASSIGNED
        assert conversation.is_bot_active is False

    async def test_isolamento_multi_tenant_na_atribuicao(
        self, db_session, conversation, attendant_user
    ) -> None:
        import uuid

        from app.core.exceptions import NotFoundError

        service = HumanHandoffService(db_session)
        request = await service.request_handoff(conversation, reason=HandoffReason.USER_REQUEST)

        with pytest.raises(NotFoundError):
            await service.assign_human(request.id, attendant_user.id, store_id=uuid.uuid4())


class TestQueueStatus:
    """Situação da fila de atendimento."""

    async def test_fila_vazia(self, db_session, store) -> None:
        service = HumanHandoffService(db_session)

        status = await service.get_queue_status(store.id)

        assert status["queued"] == 0
        assert status["items"] == []

    async def test_ordenacao_por_prioridade(
        self, db_session, store, customer, conversation
    ) -> None:
        from app.models.conversation import Conversation, empty_context

        service = HumanHandoffService(db_session)

        segunda = Conversation(
            store_id=store.id,
            customer_id=customer.id,
            phone="5511977776666",
            context=empty_context(),
        )
        db_session.add(segunda)
        await db_session.flush()

        await service.request_handoff(conversation, reason=HandoffReason.STATE_TIMEOUT)
        await service.request_handoff(segunda, reason=HandoffReason.COMPLAINT)

        status = await service.get_queue_status(store.id)

        assert status["queued"] == 2
        assert status["items"][0]["priority"] == "urgent"

    async def test_conta_atendentes_disponiveis(
        self, db_session, store, attendant_user, admin_user
    ) -> None:
        service = HumanHandoffService(db_session)

        status = await service.get_queue_status(store.id)

        assert status["available_agents"] == 2

    async def test_transcricao_da_conversa(self, db_session, store, conversation) -> None:
        from app.models.message import Message
        from app.utils.constants import MessageDirection

        db_session.add_all(
            [
                Message(
                    conversation_id=conversation.id,
                    store_id=store.id,
                    direction=MessageDirection.INBOUND,
                    content="oi",
                    is_from_bot=False,
                ),
                Message(
                    conversation_id=conversation.id,
                    store_id=store.id,
                    direction=MessageDirection.OUTBOUND,
                    content="Olá! Como posso ajudar?",
                ),
            ]
        )
        await db_session.flush()

        service = HumanHandoffService(db_session)
        transcript = await service.get_conversation_transcript(conversation.id)

        assert len(transcript) == 2
        assert transcript[0]["content"] == "oi"


class TestHandoffMessages:
    """Mensagens enviadas ao cliente e à equipe."""

    @pytest.mark.parametrize(
        ("motivo", "trecho"),
        [
            (HandoffReason.COMPLAINT, "Sinto muito"),
            (HandoffReason.USER_REQUEST, "Claro!"),
            (HandoffReason.NOT_UNDERSTOOD, "não entendi"),
        ],
    )
    def test_mensagem_ao_cliente(self, motivo, trecho: str) -> None:
        message = HumanHandoffService.build_handoff_message(motivo)
        assert trecho in message

    def test_notificacao_da_equipe(self) -> None:
        message = HumanHandoffService.build_team_notification(
            {
                "store_name": "Loja Teste",
                "customer_phone": "(11) 99999-8888",
                "reason": "Reclamação detectada",
                "priority": "urgent",
                "state": "cart_review",
                "cart_total": 159.8,
            }
        )

        assert "🚨" in message
        assert "Loja Teste" in message
        assert "R$ 159.80" in message
