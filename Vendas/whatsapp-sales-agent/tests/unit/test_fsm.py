"""Testes da máquina de estados finita da conversa."""

from __future__ import annotations

import pytest

from app.core.exceptions import InvalidStateTransitionError
from app.services.conversation_service import ConversationService
from app.utils.constants import ALLOWED_TRANSITIONS, ConversationState

pytestmark = pytest.mark.unit

S = ConversationState


class TestTransitionRules:
    """Regras declaradas de transição entre estados."""

    @pytest.mark.parametrize(
        ("current", "target"),
        [
            (S.GREETING, S.NEED_IDENTIFICATION),
            (S.NEED_IDENTIFICATION, S.PRESENTING_OPTIONS),
            (S.PRESENTING_OPTIONS, S.ANSWERING_QUESTIONS),
            (S.PRESENTING_OPTIONS, S.CART_REVIEW),
            (S.ANSWERING_QUESTIONS, S.CART_REVIEW),
            (S.ANSWERING_QUESTIONS, S.PRESENTING_OPTIONS),
            (S.CART_REVIEW, S.CHECKOUT),
            (S.CART_REVIEW, S.PRESENTING_OPTIONS),
            (S.CHECKOUT, S.PAYMENT_PENDING),
            (S.PAYMENT_PENDING, S.ORDER_CONFIRMED),
            (S.PAYMENT_PENDING, S.CART_REVIEW),
            (S.ORDER_CONFIRMED, S.POST_SALE),
            (S.HUMAN_HANDOFF, S.GREETING),
        ],
    )
    def test_transicoes_validas(self, current: S, target: S) -> None:
        assert ConversationService.can_transition(current, target) is True

    @pytest.mark.parametrize(
        ("current", "target"),
        [
            (S.GREETING, S.CHECKOUT),
            (S.GREETING, S.PAYMENT_PENDING),
            (S.NEED_IDENTIFICATION, S.ORDER_CONFIRMED),
            (S.PRESENTING_OPTIONS, S.PAYMENT_PENDING),
            (S.CART_REVIEW, S.ORDER_CONFIRMED),
            (S.CHECKOUT, S.ORDER_CONFIRMED),
            (S.ORDER_CONFIRMED, S.CHECKOUT),
            (S.HUMAN_HANDOFF, S.CHECKOUT),
        ],
    )
    def test_transicoes_invalidas(self, current: S, target: S) -> None:
        assert ConversationService.can_transition(current, target) is False

    @pytest.mark.parametrize("current", list(ConversationState))
    def test_handoff_alcancavel_de_qualquer_estado(self, current: S) -> None:
        """Escalonamento não pode depender de onde a conversa estava."""
        assert ConversationService.can_transition(current, S.HUMAN_HANDOFF) is True

    @pytest.mark.parametrize("state", list(ConversationState))
    def test_permanecer_no_mesmo_estado_e_valido(self, state: S) -> None:
        assert ConversationService.can_transition(state, state) is True

    def test_todos_os_estados_tem_regra_declarada(self) -> None:
        """Nenhum estado pode ficar sem transições definidas."""
        assert set(ALLOWED_TRANSITIONS) == set(ConversationState)

    def test_pos_venda_reinicia_o_ciclo(self) -> None:
        """Cliente que volta a comprar recomeça pelo início."""
        assert ConversationService.can_transition(S.POST_SALE, S.GREETING) is True


class TestTransitionExecution:
    """Aplicação das transições sobre a conversa."""

    async def test_transicao_valida_atualiza_estado(self, db_session, conversation) -> None:
        service = ConversationService(db_session)

        result = service.transition(conversation, S.NEED_IDENTIFICATION)

        assert result is S.NEED_IDENTIFICATION
        assert conversation.current_state is S.NEED_IDENTIFICATION
        assert conversation.previous_state is S.GREETING

    async def test_transicao_invalida_levanta_em_modo_estrito(
        self, db_session, conversation
    ) -> None:
        service = ConversationService(db_session)

        with pytest.raises(InvalidStateTransitionError) as exc:
            service.transition(conversation, S.CHECKOUT)

        assert exc.value.details == {"from": "greeting", "to": "checkout"}
        assert conversation.current_state is S.GREETING

    async def test_transicao_invalida_e_ignorada_em_modo_permissivo(
        self, db_session, conversation
    ) -> None:
        """O LLM sugere transições erradas; ignorar é melhor que quebrar."""
        service = ConversationService(db_session)

        result = service.transition(conversation, S.CHECKOUT, strict=False)

        assert result is S.GREETING
        assert conversation.current_state is S.GREETING

    async def test_transicao_registra_momento_de_entrada(self, db_session, conversation) -> None:
        service = ConversationService(db_session)
        before = conversation.state_entered_at

        service.transition(conversation, S.NEED_IDENTIFICATION)

        assert conversation.state_entered_at >= before

    async def test_fluxo_completo_ate_pos_venda(self, db_session, conversation) -> None:
        """Percorre o funil inteiro pelas transições válidas."""
        service = ConversationService(db_session)
        caminho = [
            S.NEED_IDENTIFICATION,
            S.PRESENTING_OPTIONS,
            S.ANSWERING_QUESTIONS,
            S.CART_REVIEW,
            S.CHECKOUT,
            S.PAYMENT_PENDING,
            S.ORDER_CONFIRMED,
            S.POST_SALE,
        ]

        for state in caminho:
            service.transition(conversation, state)

        assert conversation.current_state is S.POST_SALE

    async def test_handoff_e_retorno_ao_bot(self, db_session, conversation) -> None:
        service = ConversationService(db_session)
        service.transition(conversation, S.NEED_IDENTIFICATION)
        service.transition(conversation, S.PRESENTING_OPTIONS)

        service.transition(conversation, S.HUMAN_HANDOFF)
        assert conversation.is_bot_active is False

        service.transition(conversation, S.GREETING)
        assert conversation.current_state is S.GREETING
        assert conversation.is_bot_active is True


class TestConversationContext:
    """Carrinho e contadores mantidos no contexto da conversa."""

    async def test_carrinho_inicia_vazio(self, conversation) -> None:
        assert conversation.cart_is_empty is True
        assert conversation.cart_total == 0

    async def test_set_cart_calcula_subtotal(self, conversation, product) -> None:
        conversation.set_cart(
            [
                {
                    "product_id": str(product.id),
                    "name": product.name,
                    "quantity": 3,
                    "unit_price": 79.90,
                }
            ]
        )

        assert float(conversation.cart_total) == pytest.approx(239.70)
        assert conversation.cart["subtotal"] == pytest.approx(239.70)

    async def test_update_context_reatribui_o_dicionario(self, conversation) -> None:
        """Mutação in-place não marca o JSONB como sujo; a reatribuição sim."""
        original = conversation.context

        conversation.update_context(last_intent="comprar")

        assert conversation.context is not original
        assert conversation.context["last_intent"] == "comprar"

    async def test_clear_cart_esvazia(self, conversation_with_cart) -> None:
        conversation_with_cart.clear_cart()
        assert conversation_with_cart.cart_is_empty is True

    async def test_contadores_de_falha_e_sentimento(self, conversation) -> None:
        assert conversation.understanding_failures == 0
        assert conversation.negative_sentiment_streak == 0

        conversation.update_context(understanding_failures=2, negative_sentiment_streak=1)

        assert conversation.understanding_failures == 2
        assert conversation.negative_sentiment_streak == 1

    async def test_to_context_expoe_o_essencial_ao_llm(self, conversation_with_cart) -> None:
        context = conversation_with_cart.to_context()

        assert context["estado"] == "cart_review"
        assert len(context["carrinho"]["itens"]) == 1
        assert context["carrinho"]["subtotal"] == pytest.approx(159.80)
