"""Testes do serviço de analytics: eventos, funil, vendas, performance e RFM."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.models.message import Message
from app.services.analytics_service import AnalyticsService
from app.utils.constants import (
    EventType,
    MessageDirection,
    OrderStatus,
    PaymentStatus,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def analytics(db_session) -> AnalyticsService:
    return AnalyticsService(db_session)


async def registrar_funil(analytics: AnalyticsService, store_id, conversation_id) -> None:
    """Registra uma conversa que percorreu o funil inteiro."""
    for event_type in (
        EventType.MESSAGE_RECEIVED,
        EventType.PRODUCT_VIEWED,
        EventType.ADDED_TO_CART,
        EventType.CHECKOUT_STARTED,
        EventType.PAYMENT_INITIATED,
        EventType.ORDER_PLACED,
    ):
        await analytics.track_event(
            store_id=store_id, event_type=event_type, conversation_id=conversation_id
        )


class TestTrackEvent:
    """Registro de eventos."""

    async def test_evento_e_persistido(self, analytics, store, conversation) -> None:
        event = await analytics.track_event(
            store_id=store.id,
            event_type=EventType.MESSAGE_RECEIVED,
            conversation_id=conversation.id,
            metadata={"intent": "comprar"},
        )

        assert event.id is not None
        assert event.event_metadata["intent"] == "comprar"

    async def test_evento_com_valor_monetario(self, analytics, store, order) -> None:
        event = await analytics.track_event(
            store_id=store.id,
            event_type=EventType.ORDER_PLACED,
            order_id=order.id,
            value=159.80,
        )

        assert event.value == Decimal("159.8")


class TestFunnel:
    """Funil de conversão."""

    async def test_funil_completo(self, analytics, store, conversation) -> None:
        await registrar_funil(analytics, store.id, conversation.id)

        funnel = await analytics.get_conversation_funnel(store.id)

        assert funnel["total_conversations"] == 1
        assert funnel["total_orders"] == 1
        assert funnel["overall_conversion_rate"] == 1.0
        assert len(funnel["steps"]) == 6

    async def test_funil_com_abandono(
        self, db_session, analytics, store, conversation, customer
    ) -> None:
        from app.models.conversation import Conversation, empty_context

        outra = Conversation(
            store_id=store.id,
            customer_id=customer.id,
            phone="5511977776666",
            context=empty_context(),
        )
        db_session.add(outra)
        await db_session.flush()

        await registrar_funil(analytics, store.id, conversation.id)
        # A segunda conversa parou no carrinho.
        for event_type in (
            EventType.MESSAGE_RECEIVED,
            EventType.PRODUCT_VIEWED,
            EventType.ADDED_TO_CART,
        ):
            await analytics.track_event(
                store_id=store.id, event_type=event_type, conversation_id=outra.id
            )

        funnel = await analytics.get_conversation_funnel(store.id)

        assert funnel["total_conversations"] == 2
        assert funnel["overall_conversion_rate"] == 0.5
        checkout = next(s for s in funnel["steps"] if s["step"] == "checkout_started")
        assert checkout["drop_off"] == 1

    async def test_funil_vazio(self, analytics, store) -> None:
        funnel = await analytics.get_conversation_funnel(store.id)

        assert funnel["total_conversations"] == 0
        assert funnel["overall_conversion_rate"] == 0.0

    async def test_periodo_customizado(self, analytics, store, conversation) -> None:
        await registrar_funil(analytics, store.id, conversation.id)

        futuro = await analytics.get_conversation_funnel(
            store.id,
            start=datetime.now(UTC) + timedelta(days=1),
            end=datetime.now(UTC) + timedelta(days=2),
        )

        assert futuro["total_conversations"] == 0


class TestSalesReport:
    """Relatório de vendas."""

    async def test_receita_e_ticket_medio(self, db_session, analytics, store, order) -> None:
        order.status = OrderStatus.PAID
        order.payment_status = PaymentStatus.APPROVED
        await db_session.flush()

        report = await analytics.get_sales_report(store.id)

        assert report["orders"] == 1
        assert report["revenue"] == pytest.approx(159.80)
        assert report["average_ticket"] == pytest.approx(159.80)

    async def test_rascunhos_nao_contam_como_receita(self, analytics, store, order) -> None:
        report = await analytics.get_sales_report(store.id)

        assert report["orders"] == 0
        assert report["revenue"] == 0.0

    async def test_quebra_por_status_e_pagamento(self, db_session, analytics, store, order) -> None:
        from app.utils.constants import PaymentMethod

        order.status = OrderStatus.PAID
        order.payment_method = PaymentMethod.PIX
        await db_session.flush()

        report = await analytics.get_sales_report(store.id)

        assert report["by_status"]["paid"]["count"] == 1
        assert report["by_payment_method"]["pix"] == 1

    async def test_ranking_de_produtos(self, db_session, analytics, store, order) -> None:
        order.status = OrderStatus.PAID
        await db_session.flush()

        report = await analytics.get_sales_report(store.id)

        assert report["top_products"]
        assert report["top_products"][0]["quantity"] == 2
        assert report["top_products"][0]["revenue"] == pytest.approx(159.80)


class TestPerformance:
    """Métricas de performance do agente."""

    async def test_tempo_de_resposta(self, db_session, analytics, store, conversation) -> None:
        db_session.add_all(
            [
                Message(
                    conversation_id=conversation.id,
                    store_id=store.id,
                    direction=MessageDirection.OUTBOUND,
                    content="resposta 1",
                    llm_response_time_ms=800,
                ),
                Message(
                    conversation_id=conversation.id,
                    store_id=store.id,
                    direction=MessageDirection.OUTBOUND,
                    content="resposta 2",
                    llm_response_time_ms=1200,
                ),
            ]
        )
        await db_session.flush()

        performance = await analytics.get_agent_performance(store.id)

        assert performance["avg_response_time_ms"] == 1000
        assert performance["max_response_time_ms"] == 1200
        assert performance["llm_responses"] == 2

    async def test_taxa_de_handoff_e_resolucao(
        self, db_session, analytics, store, conversation
    ) -> None:
        from app.utils.constants import ConversationState

        conversation.current_state = ConversationState.HUMAN_HANDOFF
        await db_session.flush()

        performance = await analytics.get_agent_performance(store.id)

        assert performance["total_conversations"] == 1
        assert performance["handoffs"] == 1
        assert performance["handoff_rate"] == 1.0
        assert performance["resolution_rate"] == 0.0

    async def test_taxa_de_conversao(
        self, db_session, analytics, store, conversation, order
    ) -> None:
        order.status = OrderStatus.PAID
        await db_session.flush()

        performance = await analytics.get_agent_performance(store.id)

        assert performance["conversion_rate"] == 1.0

    async def test_satisfacao_media(self, db_session, analytics, store, conversation) -> None:
        conversation.satisfaction_score = 4.5
        await db_session.flush()

        performance = await analytics.get_agent_performance(store.id)

        assert performance["avg_satisfaction"] == 4.5

    async def test_contagem_de_erros(self, analytics, store, conversation) -> None:
        await analytics.track_event(
            store_id=store.id,
            event_type=EventType.ERROR,
            conversation_id=conversation.id,
            metadata={"error": "timeout"},
        )

        performance = await analytics.get_agent_performance(store.id)

        assert performance["errors"] == 1

    async def test_loja_sem_dados(self, analytics, store) -> None:
        performance = await analytics.get_agent_performance(store.id)

        assert performance["total_conversations"] == 0
        assert performance["handoff_rate"] == 0.0


class TestSegments:
    """Segmentação RFM."""

    async def test_cliente_novo_sem_compras(self, analytics, store, customer) -> None:
        segments = await analytics.get_customer_segments(store.id)

        assert segments["total_customers"] == 1
        assert segments["segments"]["new"]["count"] == 1

    async def test_campeao(self, db_session, analytics, store, customer) -> None:
        customer.total_orders = 12
        customer.total_spent = Decimal("5000.00")
        customer.last_contact_at = datetime.now(UTC)
        await db_session.flush()

        segments = await analytics.get_customer_segments(store.id)

        assert segments["segments"]["champions"]["count"] == 1
        assert segments["segments"]["champions"]["total_value"] == 5000.0

    async def test_em_risco(self, db_session, analytics, store, customer) -> None:
        customer.total_orders = 4
        customer.total_spent = Decimal("800.00")
        customer.last_contact_at = datetime.now(UTC) - timedelta(days=200)
        await db_session.flush()

        segments = await analytics.get_customer_segments(store.id)

        assert segments["segments"]["at_risk"]["count"] == 1

    async def test_perdido(self, db_session, analytics, store, customer) -> None:
        customer.total_orders = 0
        customer.last_contact_at = datetime.now(UTC) - timedelta(days=400)
        await db_session.flush()

        segments = await analytics.get_customer_segments(store.id)

        assert segments["segments"]["lost"]["count"] == 1

    async def test_bloqueados_ficam_de_fora(self, db_session, analytics, store, customer) -> None:
        customer.is_blocked = True
        await db_session.flush()

        segments = await analytics.get_customer_segments(store.id)

        assert segments["total_customers"] == 0


class TestDashboard:
    """Resumo da tela inicial."""

    async def test_resumo_do_dia(self, db_session, analytics, store, conversation, order) -> None:
        order.status = OrderStatus.PAID
        await db_session.flush()

        summary = await analytics.get_dashboard_summary(store.id)

        assert summary["today"]["conversations"] == 1
        assert summary["today"]["orders"] == 1
        assert summary["today"]["revenue"] == pytest.approx(159.80)
        assert "trends" in summary

    async def test_conta_handoffs_pendentes(
        self, db_session, analytics, store, conversation
    ) -> None:
        from app.utils.constants import ConversationState

        conversation.current_state = ConversationState.HUMAN_HANDOFF
        await db_session.flush()

        summary = await analytics.get_dashboard_summary(store.id)

        assert summary["pending_handoffs"] == 1

    async def test_tendencia_sem_base_anterior(self, analytics, store) -> None:
        summary = await analytics.get_dashboard_summary(store.id)

        assert summary["trends"]["orders"] == 0.0

    def test_calculo_de_tendencia(self) -> None:
        assert AnalyticsService._trend(150, 100) == 0.5
        assert AnalyticsService._trend(50, 100) == -0.5
        assert AnalyticsService._trend(10, 0) == 1.0
        assert AnalyticsService._trend(0, 0) == 0.0
