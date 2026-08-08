"""Testes de construção de prompts e parsing das respostas do LLM."""

from __future__ import annotations

import json

import pytest

from app.prompts.intent_classifier import build_intent_prompt, parse_intent_response
from app.prompts.response_parser import (
    FALLBACK_RESPONSES,
    build_fallback_response,
    parse_llm_response,
)
from app.prompts.system_prompt import build_system_prompt, build_user_prompt
from app.utils.constants import ConversationState, Intent, RetailType, ToneOfVoice

pytestmark = pytest.mark.unit


class TestSystemPrompt:
    """Montagem dinâmica do prompt de sistema."""

    def test_inclui_identidade_da_loja(self, store) -> None:
        prompt = build_system_prompt(store)

        assert store.agent_name in prompt
        assert store.name in prompt
        assert store.target_audience in prompt
        assert store.differentiator in prompt
        assert store.exchange_policy in prompt

    def test_inclui_regras_e_formato(self, store) -> None:
        prompt = build_system_prompt(store)

        assert "NUNCA invente" in prompt
        assert "Máximo 3 linhas" in prompt
        assert "FORMATO DA RESPOSTA" in prompt
        assert "human_handoff_needed" in prompt

    def test_tom_de_voz_muda_o_prompt(self, store) -> None:
        store.tone_of_voice = ToneOfVoice.FRIENDLY
        amigavel = build_system_prompt(store)

        store.tone_of_voice = ToneOfVoice.FORMAL
        formal = build_system_prompt(store)

        assert amigavel != formal
        assert "senhor/senhora" in formal

    def test_segmento_muda_as_orientacoes(self, store) -> None:
        store.retail_type = RetailType.PHARMACY
        prompt = build_system_prompt(store)

        assert "NUNCA indique medicamento" in prompt

    def test_loja_fechada_gera_aviso(self, store) -> None:
        prompt = build_system_prompt(store, is_open=False, next_opening="amanhã às 09:00")

        assert "FECHADA" in prompt
        assert "amanhã às 09:00" in prompt

    def test_instrucoes_customizadas_da_loja(self, store) -> None:
        store.custom_instructions = "Sempre ofereça o cartão fidelidade."
        prompt = build_system_prompt(store)

        assert "cartão fidelidade" in prompt

    def test_contexto_do_cliente(self, store, customer) -> None:
        prompt = build_system_prompt(store, customer_context=customer.to_context())

        assert "CLIENTE ATUAL" in prompt
        assert "Maria" in prompt

    def test_meios_de_pagamento_descritos(self, store) -> None:
        prompt = build_system_prompt(store)

        assert "Pix" in prompt
        assert "6x" in prompt  # max_installments da fixture

    def test_frete_gratis_descrito(self, store) -> None:
        prompt = build_system_prompt(store)
        assert "frete grátis acima de R$ 299,00" in prompt


class TestUserPrompt:
    """Montagem do prompt de usuário com contexto da rodada."""

    def test_inclui_mensagem_estado_e_catalogo(self, conversation, product) -> None:
        prompt = build_user_prompt(
            message="quero uma camiseta preta",
            conversation_context=conversation.to_context(),
            catalog=[product.to_context()],
            history=[],
        )

        assert "quero uma camiseta preta" in prompt
        assert "ESTADO ATUAL" in prompt
        assert product.name in prompt

    def test_historico_formatado(self, conversation) -> None:
        prompt = build_user_prompt(
            message="e em azul?",
            conversation_context=conversation.to_context(),
            catalog=[],
            history=[
                {"role": "user", "content": "tem camiseta?"},
                {"role": "assistant", "content": "Temos sim!"},
            ],
        )

        assert "Cliente: tem camiseta?" in prompt
        assert "Você: Temos sim!" in prompt

    def test_catalogo_vazio_orienta_o_modelo(self, conversation) -> None:
        prompt = build_user_prompt(
            message="tem guarda-chuva?",
            conversation_context=conversation.to_context(),
            catalog=[],
            history=[],
        )

        assert "nenhum produto correspondente" in prompt

    def test_contexto_extra_incluido(self, conversation) -> None:
        prompt = build_user_prompt(
            message="qual o frete?",
            conversation_context=conversation.to_context(),
            catalog=[],
            history=[],
            extra_context={"opcoes_frete": [{"name": "PAC", "price": 19.9}]},
        )

        assert "INFORMAÇÕES ADICIONAIS" in prompt
        assert "PAC" in prompt


class TestResponseParser:
    """Parsing e normalização da resposta do LLM."""

    def test_json_valido(self) -> None:
        raw = json.dumps(
            {
                "message": "Temos sim!",
                "actions": ["search_catalog"],
                "products_to_show": ["550e8400-e29b-41d4-a716-446655440000"],
                "questions_to_ask": ["Qual tamanho?"],
                "state_transition": "presenting_options",
                "human_handoff_needed": False,
                "urgency_level": "normal",
            }
        )

        response = parse_llm_response(raw)

        assert response.message == "Temos sim!"
        assert response.actions == ["search_catalog"]
        assert response.state_transition is ConversationState.PRESENTING_OPTIONS
        assert response.from_fallback is False

    def test_json_dentro_de_markdown(self) -> None:
        raw = '```json\n{"message": "Oi!", "actions": []}\n```'

        assert parse_llm_response(raw).message == "Oi!"

    def test_json_com_texto_ao_redor(self) -> None:
        raw = 'Claro! Aqui está:\n{"message": "Temos sim!"}\nEspero ter ajudado.'

        assert parse_llm_response(raw).message == "Temos sim!"

    def test_resposta_em_prosa_vira_mensagem(self) -> None:
        """Melhor entregar a resposta em texto do que ficar mudo."""
        response = parse_llm_response("Temos essa camiseta em preto e branco!")

        assert "camiseta" in response.message
        assert response.from_fallback is True

    def test_resposta_vazia_escala(self) -> None:
        response = parse_llm_response("")

        assert response.human_handoff_needed is True
        assert response.from_fallback is True

    def test_json_invalido_usa_o_texto(self) -> None:
        response = parse_llm_response('{"message": "sem fechar')
        assert response.from_fallback is True

    def test_campos_em_portugues_sao_aceitos(self) -> None:
        raw = json.dumps({"mensagem": "Olá!", "acoes": ["search_catalog"]})

        response = parse_llm_response(raw)

        assert response.message == "Olá!"
        assert response.actions == ["search_catalog"]

    def test_acoes_desconhecidas_sao_descartadas(self) -> None:
        raw = json.dumps({"message": "ok", "actions": ["hackear_o_banco", "add_to_cart"]})

        assert parse_llm_response(raw).actions == ["add_to_cart"]

    def test_ids_invalidos_sao_descartados(self) -> None:
        raw = json.dumps(
            {
                "message": "ok",
                "products_to_show": ["não-é-uuid", "550e8400-e29b-41d4-a716-446655440000"],
            }
        )

        response = parse_llm_response(raw)

        assert response.products_to_show == ["550e8400-e29b-41d4-a716-446655440000"]

    def test_limita_produtos_exibidos(self) -> None:
        import uuid

        raw = json.dumps(
            {"message": "ok", "products_to_show": [str(uuid.uuid4()) for _ in range(10)]}
        )

        assert len(parse_llm_response(raw).products_to_show) == 3

    def test_estado_invalido_vira_none(self) -> None:
        raw = json.dumps({"message": "ok", "state_transition": "estado_inexistente"})

        assert parse_llm_response(raw).state_transition is None

    @pytest.mark.parametrize(
        ("valor", "esperado"),
        [("high", "high"), ("alta", "high"), ("urgente", "high"), ("qualquer", "normal")],
    )
    def test_normalizacao_de_urgencia(self, valor: str, esperado: str) -> None:
        raw = json.dumps({"message": "ok", "urgency_level": valor})

        assert parse_llm_response(raw).urgency_level == esperado

    @pytest.mark.parametrize(
        ("valor", "esperado"),
        [(True, True), ("true", True), ("sim", True), (1, True), (False, False), ("não", False)],
    )
    def test_normalizacao_de_booleano(self, valor, esperado: bool) -> None:
        raw = json.dumps({"message": "ok", "human_handoff_needed": valor})

        assert parse_llm_response(raw).human_handoff_needed is esperado

    def test_mensagem_ausente_usa_fallback(self) -> None:
        raw = json.dumps({"actions": ["search_catalog"]})

        assert parse_llm_response(raw).message == "Como posso te ajudar?"

    def test_helper_has_action(self) -> None:
        response = parse_llm_response(json.dumps({"message": "ok", "actions": ["add_to_cart"]}))

        assert response.has_action("add_to_cart") is True
        assert response.has_action("create_payment") is False


class TestFallbackResponses:
    """Respostas pré-programadas usadas quando o LLM falha."""

    @pytest.mark.parametrize("state", list(ConversationState))
    def test_todos_os_estados_tem_fallback(self, state: ConversationState) -> None:
        assert state in FALLBACK_RESPONSES
        assert FALLBACK_RESPONSES[state].strip()

    def test_fallback_marca_a_origem(self) -> None:
        response = build_fallback_response(ConversationState.GREETING)

        assert response.from_fallback is True
        assert response.message == FALLBACK_RESPONSES[ConversationState.GREETING]

    def test_fallback_com_handoff_eleva_a_urgencia(self) -> None:
        response = build_fallback_response(ConversationState.CHECKOUT, handoff=True)

        assert response.human_handoff_needed is True
        assert response.urgency_level == "high"

    def test_fallback_nunca_cita_preco_ou_estoque(self) -> None:
        """O fallback não tem acesso ao catálogo; não pode inventar dados."""
        for message in FALLBACK_RESPONSES.values():
            assert "R$" not in message
            assert "unidades em estoque" not in message


class TestIntentClassifierPrompt:
    """Prompt e parsing do classificador de intenção via LLM."""

    def test_prompt_lista_as_categorias(self) -> None:
        messages = build_intent_prompt("quero comprar")

        system = messages[0]["content"]
        assert all(intent.value in system for intent in Intent)
        assert "APENAS" in system

    def test_prompt_inclui_historico(self) -> None:
        messages = build_intent_prompt("sim", history=["tem camiseta preta?"])

        assert "tem camiseta preta?" in messages[1]["content"]

    @pytest.mark.parametrize(
        ("resposta", "esperado"),
        [
            ("comprar", Intent.COMPRAR),
            ("  COMPRAR  ", Intent.COMPRAR),
            ('"reclamacao"', Intent.RECLAMACAO),
            ("A categoria é: rastreio", Intent.RASTREIO),
            ("categoria_inexistente", Intent.OUTRO),
            ("", Intent.OUTRO),
            (None, Intent.OUTRO),
        ],
    )
    def test_parsing_da_resposta(self, resposta, esperado: Intent) -> None:
        assert parse_intent_response(resposta) is esperado
