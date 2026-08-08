"""Testes de integração do pipeline de atendimento ponta a ponta.

Exercitam o :class:`ConversationService` real contra o banco, com apenas os
provedores externos (LLM e WhatsApp) substituídos por dublês.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest

from app.models.conversation import Conversation
from app.models.message import Message
from app.services.conversation_service import ConversationService
from app.services.llm_service import LLMService, llm_circuit
from app.services.whatsapp_service import InboundMessage
from app.utils.constants import (
    ConversationState,
    ConversationStatus,
    EventType,
    MessageDirection,
    MessageType,
)
from tests.conftest import llm_json

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def circuito_limpo():
    await llm_circuit.reset()
    yield
    await llm_circuit.reset()


@pytest.fixture
def service(db_session, fake_openai, fake_whatsapp, fake_redis) -> ConversationService:
    """Serviço de conversa com os provedores externos substituídos."""
    return ConversationService(
        db_session,
        llm_service=LLMService(client=fake_openai, redis_client=fake_redis),
        whatsapp_service=fake_whatsapp,
    )


def inbound(text: str, *, phone: str = "5511999998888") -> InboundMessage:
    """Monta uma mensagem recebida com ID único."""
    return InboundMessage(
        phone=phone,
        message_id=f"wamid-{uuid.uuid4().hex[:12]}",
        content=text,
        message_type=MessageType.TEXT,
        timestamp=datetime.now(UTC),
        push_name="Maria",
    )


class TestMessageProcessing:
    """Recebimento → processamento → resposta."""

    async def test_primeira_mensagem_cria_cliente_e_conversa(
        self, db_session, store, service, fake_openai, fake_whatsapp
    ) -> None:
        fake_openai.queue(llm_json("Oi! Bem-vinda 😊 O que você procura hoje?"))

        result = await service.process_inbound_message(store, inbound("oi"))

        assert result.conversation_id is not None
        assert result.sent is True
        assert fake_whatsapp.last_message.startswith("Oi!")

        conversation = await db_session.get(Conversation, result.conversation_id)
        assert conversation.customer_id is not None
        assert conversation.message_count == 2  # entrada + saída

    async def test_mensagem_e_resposta_sao_persistidas(
        self, db_session, store, service, fake_openai
    ) -> None:
        from sqlalchemy import select

        fake_openai.queue(llm_json("Temos sim!"))

        result = await service.process_inbound_message(store, inbound("tem camiseta?"))

        messages = (
            (
                await db_session.execute(
                    select(Message)
                    .where(Message.conversation_id == result.conversation_id)
                    .order_by(Message.created_at)
                )
            )
            .scalars()
            .all()
        )

        assert len(messages) == 2
        assert messages[0].direction is MessageDirection.INBOUND
        assert messages[0].content == "tem camiseta?"
        assert messages[1].direction is MessageDirection.OUTBOUND
        assert messages[1].llm_model == "gpt-4o-mini"

    async def test_mensagem_duplicada_e_descartada(
        self, store, service, fake_openai, fake_whatsapp
    ) -> None:
        """Provedores reentregam webhooks; processar duas vezes duplicaria tudo."""
        message = inbound("oi")
        fake_openai.queue(llm_json("Oi!"), llm_json("Oi de novo!"))

        await service.process_inbound_message(store, message)
        segunda = await service.process_inbound_message(store, message)

        assert segunda.skipped_reason == "duplicate_message"
        assert len(fake_whatsapp.sent) == 1

    async def test_cliente_bloqueado_e_ignorado(
        self, db_session, store, customer, service, fake_whatsapp
    ) -> None:
        customer.is_blocked = True
        await db_session.flush()

        result = await service.process_inbound_message(store, inbound("oi"))

        assert result.skipped_reason == "customer_blocked"
        assert fake_whatsapp.sent == []

    async def test_intencao_e_sentimento_registrados(self, store, service, fake_openai) -> None:
        fake_openai.queue(llm_json("Que bom que gostou!"))

        result = await service.process_inbound_message(
            store, inbound("adorei o atendimento, quero comprar!")
        )

        assert result.intent is not None
        assert result.sentiment > 0

    async def test_eventos_analiticos_sao_gravados(
        self, db_session, store, service, fake_openai
    ) -> None:
        from sqlalchemy import select

        from app.models.analytics import AnalyticsEvent

        fake_openai.queue(llm_json("Oi!"))

        await service.process_inbound_message(store, inbound("oi"))

        events = (
            (
                await db_session.execute(
                    select(AnalyticsEvent.event_type).where(AnalyticsEvent.store_id == store.id)
                )
            )
            .scalars()
            .all()
        )

        assert EventType.MESSAGE_RECEIVED in events
        assert EventType.MESSAGE_SENT in events


class TestStateProgression:
    """Avanço da FSM ao longo da conversa."""

    async def test_saudacao_avanca_para_identificacao(
        self, db_session, store, service, fake_openai
    ) -> None:
        fake_openai.queue(llm_json("Oi! O que você procura?"))

        result = await service.process_inbound_message(store, inbound("oi"))

        assert result.state is ConversationState.NEED_IDENTIFICATION

    async def test_produto_encontrado_avanca_para_opcoes(
        self, db_session, store, product, service, fake_openai
    ) -> None:
        fake_openai.queue(
            llm_json("Oi! O que procura?"),
            llm_json(
                "Temos essa! 😊",
                products=[str(product.id)],
                state="presenting_options",
            ),
        )

        await service.process_inbound_message(store, inbound("oi"))
        result = await service.process_inbound_message(store, inbound("quero camiseta preta"))

        assert result.state is ConversationState.PRESENTING_OPTIONS

    async def test_transicao_invalida_do_llm_e_ignorada(
        self, db_session, store, service, fake_openai
    ) -> None:
        """O modelo às vezes pula etapas; a FSM não deixa."""
        fake_openai.queue(llm_json("Vamos pagar!", state="payment_pending"))

        result = await service.process_inbound_message(store, inbound("oi"))

        assert result.state is not ConversationState.PAYMENT_PENDING

    async def test_catalogo_e_enviado_ao_llm(self, store, product, service, fake_openai) -> None:
        fake_openai.queue(llm_json("Temos sim!"))

        await service.process_inbound_message(store, inbound("quero camiseta"))

        user_prompt = fake_openai.calls[0]["messages"][1]["content"]
        assert product.name in user_prompt
        assert "CATÁLOGO DISPONÍVEL" in user_prompt


class TestCartActions:
    """Ações do modelo que alteram o carrinho."""

    async def test_add_to_cart_insere_o_item(
        self, db_session, store, product, service, fake_openai
    ) -> None:
        fake_openai.queue(llm_json("Oi! O que procura?"))
        await service.process_inbound_message(store, inbound("oi"))

        fake_openai.queue(
            llm_json(
                "Adicionei ao carrinho! 🛒",
                actions=["add_to_cart"],
                products=[str(product.id)],
                state="cart_review",
            )
        )
        result = await service.process_inbound_message(
            store, inbound("quero 2 camisetas pretas tamanho M")
        )

        conversation = await db_session.get(Conversation, result.conversation_id)
        assert "add_to_cart" in result.actions_executed
        assert len(conversation.cart_items) == 1
        assert conversation.cart_items[0]["quantity"] == 2
        assert conversation.cart_items[0]["attributes"] == {"cor": "preto", "tamanho": "M"}

    async def test_estoque_insuficiente_nao_derruba_o_turno(
        self, db_session, store, product, service, fake_openai, fake_whatsapp
    ) -> None:
        product.stock_quantity = 1
        await db_session.flush()

        fake_openai.queue(llm_json("Oi!"))
        await service.process_inbound_message(store, inbound("oi"))

        fake_openai.queue(
            llm_json(
                "Vou adicionar!",
                actions=["add_to_cart"],
                products=[str(product.id)],
            )
        )
        result = await service.process_inbound_message(store, inbound("quero 50 unidades"))

        assert "add_to_cart" not in result.actions_executed
        assert result.sent is True  # o cliente recebeu resposta mesmo assim

    async def test_evento_de_carrinho_e_registrado(
        self, db_session, store, product, service, fake_openai
    ) -> None:
        from sqlalchemy import select

        from app.models.analytics import AnalyticsEvent

        fake_openai.queue(llm_json("Oi!"))
        await service.process_inbound_message(store, inbound("oi"))

        fake_openai.queue(
            llm_json("Adicionado!", actions=["add_to_cart"], products=[str(product.id)])
        )
        await service.process_inbound_message(store, inbound("quero essa"))

        events = (
            (
                await db_session.execute(
                    select(AnalyticsEvent).where(
                        AnalyticsEvent.event_type == EventType.ADDED_TO_CART
                    )
                )
            )
            .scalars()
            .all()
        )

        assert len(events) == 1
        assert events[0].product_id == product.id


class TestHandoffFlow:
    """Escalonamento para humano e retorno ao bot."""

    async def test_comando_humano_escala_sem_chamar_o_llm(
        self, db_session, store, service, fake_openai, fake_whatsapp
    ) -> None:
        result = await service.process_inbound_message(store, inbound("/humano"))

        assert result.handoff is True
        assert result.state is ConversationState.HUMAN_HANDOFF
        assert fake_openai.calls == []  # economiza token quando a decisão é óbvia
        assert "equipe" in fake_whatsapp.last_message

    async def test_reclamacao_escala_com_prioridade_urgente(
        self, db_session, store, service
    ) -> None:
        from sqlalchemy import select

        from app.models.handoff import HandoffRequest

        result = await service.process_inbound_message(
            store, inbound("que absurdo! produto com defeito, péssimo!")
        )

        assert result.handoff is True

        request = (
            await db_session.execute(
                select(HandoffRequest).where(
                    HandoffRequest.conversation_id == result.conversation_id
                )
            )
        ).scalar_one()
        assert request.priority.value == "urgent"

    async def test_bot_fica_em_silencio_apos_handoff(
        self, db_session, store, service, fake_whatsapp
    ) -> None:
        await service.process_inbound_message(store, inbound("/humano"))
        enviadas = len(fake_whatsapp.sent)

        result = await service.process_inbound_message(store, inbound("alguém aí?"))

        assert result.skipped_reason == "human_handoff_active"
        assert len(fake_whatsapp.sent) == enviadas

    async def test_retorno_ao_bot_reativa_o_atendimento(
        self, db_session, store, service, fake_openai, fake_whatsapp
    ) -> None:
        result = await service.process_inbound_message(store, inbound("/humano"))
        conversation = await db_session.get(Conversation, result.conversation_id)

        await service.return_to_bot(conversation)

        fake_openai.queue(llm_json("Oi de novo! Como posso ajudar?"))
        retomada = await service.process_inbound_message(store, inbound("oi"))

        assert retomada.handoff is False
        assert retomada.sent is True
        assert conversation.status is ConversationStatus.ACTIVE

    async def test_falha_do_llm_escala_e_responde(
        self, db_session, store, service, fake_openai, fake_whatsapp
    ) -> None:
        fake_openai.error = RuntimeError("connection refused")

        result = await service.process_inbound_message(store, inbound("quero comprar"))

        assert result.handoff is True
        assert fake_whatsapp.last_message  # o cliente nunca fica sem resposta

    async def test_handoff_pedido_pelo_proprio_modelo(
        self, db_session, store, service, fake_openai
    ) -> None:
        fake_openai.queue(llm_json("Vou te passar para a equipe.", handoff=True))

        result = await service.process_inbound_message(store, inbound("questão complexa"))

        assert result.handoff is True
        assert result.state is ConversationState.HUMAN_HANDOFF


class TestConcurrency:
    """Várias conversas simultâneas na mesma loja."""

    async def test_conversas_paralelas_sao_independentes(
        self, engine, store, fake_openai, fake_redis
    ) -> None:
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

        from tests.conftest import FakeWhatsApp

        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        telefones = ["5511911111111", "5511922222222", "5511933333333"]

        async def atender(phone: str) -> str | None:
            async with factory() as session:
                whatsapp = FakeWhatsApp()
                service = ConversationService(
                    session,
                    llm_service=LLMService(client=FakeOpenAIPerPhone(phone), redis_client=None),
                    whatsapp_service=whatsapp,
                )
                result = await service.process_inbound_message(
                    store, inbound(f"oi, sou o {phone}", phone=phone)
                )
                await session.commit()
                return str(result.conversation_id)

        ids = await asyncio.gather(*(atender(phone) for phone in telefones))

        assert len(set(ids)) == 3  # uma conversa por telefone

    async def test_mesma_conversa_e_reaproveitada(
        self, db_session, store, service, fake_openai
    ) -> None:
        fake_openai.queue(llm_json("Oi!"), llm_json("Claro!"))

        primeira = await service.process_inbound_message(store, inbound("oi"))
        segunda = await service.process_inbound_message(store, inbound("quero comprar"))

        assert primeira.conversation_id == segunda.conversation_id


class FakeOpenAIPerPhone:
    """Cliente falso que devolve uma resposta previsível por telefone."""

    def __init__(self, phone: str) -> None:
        self.phone = phone
        outer = self

        class Completions:
            async def create(self, **_kwargs):
                from tests.conftest import FakeCompletion

                return FakeCompletion(llm_json(f"Olá, {outer.phone}!"))

        class Chat:
            completions = Completions()

        self.chat = Chat()
