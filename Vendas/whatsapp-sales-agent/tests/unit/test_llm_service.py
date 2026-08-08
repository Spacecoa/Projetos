"""Testes de resiliência do serviço de LLM: retry, fallback, cache e circuito."""

from __future__ import annotations

import pytest

from app.core.circuit_breaker import CircuitBreaker, CircuitState
from app.core.exceptions import CircuitBreakerOpenError, LLMError
from app.services.llm_service import LLMService, llm_circuit
from app.utils.constants import ConversationState, Intent
from tests.conftest import FakeOpenAI, llm_json

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
async def circuito_limpo() -> None:
    """Zera o circuito global entre os testes."""
    await llm_circuit.reset()
    yield
    await llm_circuit.reset()


class TestCallLLM:
    """Chamada ao modelo com retry e troca de modelo."""

    async def test_chamada_bem_sucedida(self, fake_openai: FakeOpenAI) -> None:
        service = LLMService(client=fake_openai)
        fake_openai.queue("resposta do modelo")

        text, model, tokens = await service.call_llm([{"role": "user", "content": "oi"}])

        assert text == "resposta do modelo"
        assert model == "gpt-4o-mini"
        assert tokens == 120

    async def test_erro_transitorio_e_repetido(self, fake_openai: FakeOpenAI) -> None:
        chamadas = {"n": 0}
        original = fake_openai.chat.completions.create

        async def falha_uma_vez(**kwargs):
            chamadas["n"] += 1
            if chamadas["n"] == 1:
                raise RuntimeError("rate limit exceeded")
            return await original(**kwargs)

        fake_openai.chat.completions.create = falha_uma_vez
        service = LLMService(client=fake_openai)

        text, _, _ = await service.call_llm([{"role": "user", "content": "oi"}])

        assert chamadas["n"] == 2
        assert text

    async def test_erro_permanente_troca_de_modelo(self, fake_openai: FakeOpenAI) -> None:
        modelos: list[str] = []

        async def registra_e_falha_no_primeiro(**kwargs):
            modelos.append(kwargs["model"])
            if kwargs["model"] == "gpt-4o-mini":
                raise ValueError("model not found")
            from tests.conftest import FakeCompletion

            return FakeCompletion("resposta do fallback")

        fake_openai.chat.completions.create = registra_e_falha_no_primeiro
        service = LLMService(client=fake_openai)

        text, model, _ = await service.call_llm([{"role": "user", "content": "oi"}])

        assert model == "gpt-3.5-turbo"
        assert text == "resposta do fallback"
        assert "gpt-4o-mini" in modelos

    async def test_falha_total_levanta_llm_error(self, fake_openai: FakeOpenAI) -> None:
        fake_openai.error = RuntimeError("connection refused")
        service = LLMService(client=fake_openai)

        with pytest.raises(LLMError):
            await service.call_llm([{"role": "user", "content": "oi"}])

    async def test_json_mode_configura_response_format(self, fake_openai: FakeOpenAI) -> None:
        service = LLMService(client=fake_openai)

        await service.call_llm([{"role": "user", "content": "oi"}], json_mode=True)

        assert fake_openai.calls[0]["response_format"] == {"type": "json_object"}


class TestGenerateResponse:
    """Geração da resposta do agente."""

    async def test_resposta_estruturada(self, store, conversation, product, fake_openai) -> None:
        fake_openai.queue(llm_json("Temos essa camiseta! 😊", products=[str(product.id)]))
        service = LLMService(client=fake_openai)

        response, meta = await service.generate_response(
            store=store,
            message="tem camiseta preta?",
            conversation_context=conversation.to_context(),
            catalog=[product.to_context()],
            history=[],
            state=ConversationState.NEED_IDENTIFICATION,
        )

        assert response.message == "Temos essa camiseta! 😊"
        assert response.products_to_show == [str(product.id)]
        assert meta["model"] == "gpt-4o-mini"
        assert meta["fallback"] is False
        assert meta["response_time_ms"] >= 0

    async def test_fallback_quando_o_llm_falha(self, store, conversation, fake_openai) -> None:
        """O cliente sempre recebe uma resposta coerente."""
        fake_openai.error = RuntimeError("connection refused")
        service = LLMService(client=fake_openai)

        response, meta = await service.generate_response(
            store=store,
            message="oi",
            conversation_context=conversation.to_context(),
            catalog=[],
            history=[],
            state=ConversationState.GREETING,
        )

        assert response.from_fallback is True
        assert response.human_handoff_needed is True
        assert response.message
        assert meta["model"] == "fallback"

    async def test_cache_evita_segunda_chamada(
        self, store, conversation, product, fake_openai, fake_redis
    ) -> None:
        service = LLMService(client=fake_openai, redis_client=fake_redis)
        fake_openai.queue(llm_json("Temos sim!"), llm_json("Resposta diferente"))

        primeira, meta_primeira = await service.generate_response(
            store=store,
            message="tem camiseta?",
            conversation_context=conversation.to_context(),
            catalog=[product.to_context()],
            history=[],
            state=ConversationState.GREETING,
        )
        segunda, meta_segunda = await service.generate_response(
            store=store,
            message="tem camiseta?",
            conversation_context=conversation.to_context(),
            catalog=[product.to_context()],
            history=[],
            state=ConversationState.GREETING,
        )

        assert meta_primeira["cached"] is False
        assert meta_segunda["cached"] is True
        assert segunda.message == primeira.message
        assert len(fake_openai.calls) == 1

    async def test_cache_considera_o_catalogo(
        self, store, conversation, products, fake_openai, fake_redis
    ) -> None:
        """A mesma pergunta com outro catálogo precisa de outra resposta."""
        service = LLMService(client=fake_openai, redis_client=fake_redis)

        await service.generate_response(
            store=store,
            message="tem camiseta?",
            conversation_context=conversation.to_context(),
            catalog=[products[0].to_context()],
            history=[],
            state=ConversationState.GREETING,
        )
        _, meta = await service.generate_response(
            store=store,
            message="tem camiseta?",
            conversation_context=conversation.to_context(),
            catalog=[products[1].to_context()],
            history=[],
            state=ConversationState.GREETING,
        )

        assert meta["cached"] is False

    async def test_respostas_com_acao_nao_sao_cacheadas(
        self, store, conversation, product, fake_openai, fake_redis
    ) -> None:
        """Cachear uma ação com efeito colateral duplicaria o carrinho."""
        service = LLMService(client=fake_openai, redis_client=fake_redis)
        fake_openai.queue(
            llm_json("Adicionado!", actions=["add_to_cart"]),
            llm_json("Adicionado de novo!", actions=["add_to_cart"]),
        )

        for _ in range(2):
            await service.generate_response(
                store=store,
                message="quero esse",
                conversation_context=conversation.to_context(),
                catalog=[product.to_context()],
                history=[],
                state=ConversationState.PRESENTING_OPTIONS,
            )

        assert len(fake_openai.calls) == 2

    async def test_loja_fechada_altera_o_prompt(self, store, conversation, fake_openai) -> None:
        service = LLMService(client=fake_openai)

        await service.generate_response(
            store=store,
            message="oi",
            conversation_context=conversation.to_context(),
            catalog=[],
            history=[],
            state=ConversationState.GREETING,
            is_open=False,
            next_opening="amanhã às 09:00",
        )

        system_prompt = fake_openai.calls[0]["messages"][0]["content"]
        assert "FECHADA" in system_prompt


class TestIntentClassification:
    """Classificação de intenção pelo LLM."""

    async def test_classificacao(self, fake_openai: FakeOpenAI) -> None:
        fake_openai.queue("comprar")
        service = LLMService(client=fake_openai)

        assert await service.classify_intent("quero isso") is Intent.COMPRAR

    async def test_falha_retorna_outro(self, fake_openai: FakeOpenAI) -> None:
        fake_openai.error = RuntimeError("timeout")
        service = LLMService(client=fake_openai)

        assert await service.classify_intent("qualquer coisa") is Intent.OUTRO


class TestCircuitBreaker:
    """Comportamento do circuit breaker."""

    async def test_abre_apos_o_limiar(self) -> None:
        breaker = CircuitBreaker("teste", failure_threshold=3, recovery_timeout=60)

        for _ in range(3):
            await breaker.record_failure()

        assert breaker.state is CircuitState.OPEN
        with pytest.raises(CircuitBreakerOpenError):
            await breaker.ensure_available()

    async def test_sucesso_zera_as_falhas(self) -> None:
        breaker = CircuitBreaker("teste", failure_threshold=3)
        await breaker.record_failure()
        await breaker.record_failure()

        await breaker.record_success()

        assert breaker.failure_count == 0
        assert breaker.state is CircuitState.CLOSED

    async def test_half_open_apos_o_timeout(self) -> None:
        breaker = CircuitBreaker("teste", failure_threshold=1, recovery_timeout=0)
        await breaker.record_failure()

        assert breaker.state is CircuitState.HALF_OPEN
        await breaker.ensure_available()  # libera a chamada de teste

    async def test_call_registra_sucesso_e_falha(self) -> None:
        breaker = CircuitBreaker("teste", failure_threshold=2)

        async def ok() -> str:
            return "ok"

        async def falha() -> str:
            raise RuntimeError("boom")

        assert await breaker.call(ok) == "ok"

        with pytest.raises(RuntimeError):
            await breaker.call(falha)
        assert breaker.failure_count == 1

    async def test_snapshot_para_health_check(self) -> None:
        breaker = CircuitBreaker("openai", failure_threshold=5)

        snapshot = breaker.snapshot()

        assert snapshot["name"] == "openai"
        assert snapshot["state"] == "closed"
        assert snapshot["threshold"] == 5

    async def test_circuito_bloqueia_chamadas_ao_llm(self, fake_openai) -> None:
        service = LLMService(client=fake_openai)
        for _ in range(llm_circuit.failure_threshold):
            await llm_circuit.record_failure()

        with pytest.raises(CircuitBreakerOpenError):
            await service.call_llm([{"role": "user", "content": "oi"}])

        assert fake_openai.calls == []
