"""Serviço de LLM com retry, circuit breaker, cache e fallback determinístico.

Camadas de resiliência, na ordem em que agem:

1. **Cache Redis** — respostas idênticas no mesmo estado são reaproveitadas.
2. **Retry com backoff exponencial** — falhas transitórias (rate limit, 5xx).
3. **Modelo de fallback** — se o modelo primário falha, tenta o secundário.
4. **Circuit breaker** — para de tentar quando o provedor está claramente fora.
5. **Resposta pré-programada** — o cliente sempre recebe algo coerente.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from app.config import settings
from app.core.circuit_breaker import CircuitBreaker
from app.core.exceptions import LLMError
from app.core.logging import logger
from app.prompts.intent_classifier import build_intent_prompt, parse_intent_response
from app.prompts.response_parser import LLMResponse, build_fallback_response, parse_llm_response
from app.prompts.system_prompt import build_system_prompt, build_user_prompt
from app.utils.constants import HISTORY_WINDOW, ConversationState, Intent
from app.utils.helpers import build_cache_key, safe_json_loads, stable_hash, to_json

if TYPE_CHECKING:
    from app.models.store import Store

#: Circuito do provedor de LLM, compartilhado pelo processo.
llm_circuit = CircuitBreaker(
    "openai",
    failure_threshold=settings.llm_circuit_breaker_threshold,
    recovery_timeout=settings.llm_circuit_breaker_timeout,
)

#: Erros que justificam nova tentativa (transitórios).
_RETRYABLE_MARKERS: tuple[str, ...] = (
    "rate limit",
    "rate_limit",
    "timeout",
    "timed out",
    "connection",
    "temporarily unavailable",
    "server error",
    "overloaded",
    "502",
    "503",
    "504",
    "529",
)


def _is_retryable(exc: Exception) -> bool:
    """Decide se a exceção do provedor merece nova tentativa."""
    text = f"{type(exc).__name__} {exc}".lower()
    return any(marker in text for marker in _RETRYABLE_MARKERS)


class LLMService:
    """Orquestra as chamadas ao modelo de linguagem.

    Args:
        client: Cliente ``AsyncOpenAI`` (injetado nos testes).
        redis_client: Redis para o cache de respostas; opcional.
    """

    def __init__(self, *, client: Any | None = None, redis_client: Any | None = None) -> None:
        self._client = client
        self._redis = redis_client
        self._last_model_used: str | None = None

    @property
    def client(self) -> Any:
        """Cliente OpenAI assíncrono, criado sob demanda."""
        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(
                api_key=settings.openai_api_key,
                timeout=settings.openai_timeout_seconds,
                max_retries=0,  # o retry é nosso, com backoff e troca de modelo
            )
        return self._client

    # --------------------------------------------------------------- API
    async def generate_response(
        self,
        *,
        store: Store,
        message: str,
        conversation_context: dict[str, Any],
        catalog: list[dict[str, Any]],
        history: list[dict[str, str]],
        customer_context: dict[str, Any] | None = None,
        extra_context: dict[str, Any] | None = None,
        state: ConversationState = ConversationState.GREETING,
        is_open: bool = True,
        next_opening: str | None = None,
    ) -> tuple[LLMResponse, dict[str, Any]]:
        """Gera a resposta do agente para a mensagem atual.

        Args:
            store: Loja (define a persona do agente).
            message: Mensagem do cliente já sanitizada.
            conversation_context: Estado e carrinho da conversa.
            catalog: Produtos relevantes para esta rodada.
            history: Últimas mensagens trocadas.
            customer_context: Resumo do cliente.
            extra_context: Dados auxiliares (frete, pedido em aberto…).
            state: Estado atual da FSM, usado no fallback.
            is_open: Se a loja está em horário de atendimento.
            next_opening: Descrição do próximo expediente.

        Returns:
            Tupla ``(resposta, metadados)``. Os metadados trazem modelo usado,
            latência, tokens e se veio do cache/fallback — tudo o que os
            relatórios de performance precisam.
        """
        started = time.perf_counter()

        system_prompt = build_system_prompt(
            store,
            is_open=is_open,
            next_opening=next_opening,
            customer_context=customer_context,
        )
        user_prompt = build_user_prompt(
            message=message,
            conversation_context=conversation_context,
            catalog=catalog,
            history=history[-HISTORY_WINDOW:],
            extra_context=extra_context,
        )

        cache_key = self._build_cache_key(store, message, state, catalog)
        cached = await self._get_cached(cache_key)
        if cached is not None:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.info("Resposta do LLM servida do cache", store_id=str(store.id))
            return cached, {
                "model": "cache",
                "response_time_ms": elapsed_ms,
                "tokens": 0,
                "cached": True,
                "fallback": False,
            }

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        try:
            raw_text, model_used, tokens = await self.call_llm(messages, json_mode=True)
        except LLMError as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.error(
                "LLM indisponível; usando resposta pré-programada",
                state=state.value,
                error=exc.message,
            )
            fallback = build_fallback_response(state, handoff=True)
            return fallback, {
                "model": "fallback",
                "response_time_ms": elapsed_ms,
                "tokens": 0,
                "cached": False,
                "fallback": True,
                "error": exc.message,
            }

        response = parse_llm_response(raw_text)
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if not response.from_fallback:
            await self._set_cached(cache_key, response)

        logger.info(
            "Resposta do LLM gerada",
            store_id=str(store.id),
            model=model_used,
            response_time_ms=elapsed_ms,
            tokens=tokens,
            handoff=response.human_handoff_needed,
        )

        return response, {
            "model": model_used,
            "response_time_ms": elapsed_ms,
            "tokens": tokens,
            "cached": False,
            "fallback": response.from_fallback,
        }

    async def call_llm(
        self,
        messages: list[dict[str, str]],
        *,
        json_mode: bool = False,
        max_tokens: int | None = None,
        temperature: float | None = None,
        model: str | None = None,
    ) -> tuple[str, str, int]:
        """Chama o modelo com retry, backoff exponencial e fallback de modelo.

        Args:
            messages: Mensagens no formato da API de chat.
            json_mode: Exige resposta em JSON (``response_format``).
            max_tokens: Limite de tokens da resposta.
            temperature: Temperatura de amostragem.
            model: Modelo específico; usa o primário da config se omitido.

        Returns:
            Tupla ``(texto, modelo_usado, tokens_consumidos)``.

        Raises:
            LLMError: Quando todas as tentativas e modelos falham.
        """
        await llm_circuit.ensure_available()

        models = [model or settings.openai_model]
        if not model and settings.openai_fallback_model != settings.openai_model:
            models.append(settings.openai_fallback_model)

        last_error: Exception | None = None

        for model_name in models:
            for attempt in range(1, settings.llm_max_retries + 1):
                try:
                    text, tokens = await self._request(
                        model_name,
                        messages,
                        json_mode=json_mode,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    )
                    await llm_circuit.record_success()
                    self._last_model_used = model_name
                    return text, model_name, tokens

                except Exception as exc:  # noqa: BLE001 - classificamos abaixo
                    last_error = exc
                    retryable = _is_retryable(exc)
                    logger.warning(
                        "Chamada ao LLM falhou",
                        model=model_name,
                        attempt=attempt,
                        retryable=retryable,
                        error=str(exc)[:300],
                    )
                    if not retryable:
                        break  # erro permanente: tenta o próximo modelo
                    if attempt < settings.llm_max_retries:
                        await asyncio.sleep(min(2 ** (attempt - 1), 8))

        await llm_circuit.record_failure()
        raise LLMError(
            f"Todas as tentativas falharam ({', '.join(models)}): {last_error}",
            payload={"models": models},
        )

    async def _request(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        json_mode: bool,
        max_tokens: int | None,
        temperature: float | None,
    ) -> tuple[str, int]:
        """Executa uma única chamada à API de chat."""
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens or settings.llm_max_tokens,
            "temperature": (settings.llm_temperature if temperature is None else temperature),
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        completion = await self.client.chat.completions.create(**kwargs)

        choices = getattr(completion, "choices", None) or []
        if not choices:
            raise LLMError("Resposta do LLM sem choices")

        content = choices[0].message.content or ""
        usage = getattr(completion, "usage", None)
        tokens = int(getattr(usage, "total_tokens", 0) or 0)
        return content, tokens

    # ------------------------------------------------------- classificação
    async def classify_intent(self, message: str, *, history: list[str] | None = None) -> Intent:
        """Classifica a intenção usando o LLM.

        Só deve ser chamado quando o classificador determinístico não conclui —
        ver :func:`app.services.nlp_utils.classify_intent`.
        """
        try:
            raw, _, _ = await self.call_llm(
                build_intent_prompt(message, history=history),
                max_tokens=12,
                temperature=0.0,
            )
            return parse_intent_response(raw)
        except LLMError as exc:
            logger.warning("Classificação de intenção via LLM falhou", error=exc.message)
            return Intent.OUTRO

    async def summarize_conversation(self, history: list[dict[str, str]]) -> str:
        """Gera um resumo curto da conversa para o handoff humano."""
        if not history:
            return ""

        transcript = "\n".join(
            f"{'Cliente' if item['role'] == 'user' else 'Agente'}: {item['content']}"
            for item in history[-20:]
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "Resuma a conversa abaixo em no máximo 3 frases objetivas, "
                    "destacando o que o cliente quer e qual é o ponto pendente. "
                    "Responda apenas o resumo."
                ),
            },
            {"role": "user", "content": transcript},
        ]
        try:
            summary, _, _ = await self.call_llm(messages, max_tokens=180, temperature=0.3)
            return summary.strip()
        except LLMError as exc:
            logger.warning("Falha ao resumir conversa", error=exc.message)
            return "Resumo indisponível — consulte o histórico completo."

    # -------------------------------------------------------------- cache
    def _build_cache_key(
        self,
        store: Store,
        message: str,
        state: ConversationState,
        catalog: list[dict[str, Any]],
    ) -> str:
        """Chave de cache que considera loja, estado, mensagem e catálogo.

        Incluir o catálogo é essencial: a mesma pergunta com outro conjunto de
        produtos precisa de outra resposta.
        """
        catalog_signature = stable_hash(
            *(f"{item.get('id')}:{item.get('preco')}:{item.get('estoque')}" for item in catalog)
        )[:16]
        message_hash = stable_hash(message.strip().lower())[:16]
        return build_cache_key("llm", store.id, state.value, message_hash, catalog_signature)

    async def _get_cached(self, key: str) -> LLMResponse | None:
        """Lê uma resposta do cache, se disponível."""
        if self._redis is None or settings.llm_cache_ttl_seconds <= 0:
            return None
        try:
            raw = await self._redis.get(key)
        except Exception as exc:  # noqa: BLE001 - cache é best-effort
            logger.debug("Falha ao ler cache do LLM", error=str(exc))
            return None

        payload = safe_json_loads(raw)
        if not payload:
            return None

        state = payload.get("state_transition")
        return LLMResponse(
            message=payload.get("message", ""),
            actions=payload.get("actions", []),
            products_to_show=payload.get("products_to_show", []),
            questions_to_ask=payload.get("questions_to_ask", []),
            state_transition=ConversationState(state) if state else None,
            human_handoff_needed=payload.get("human_handoff_needed", False),
            urgency_level=payload.get("urgency_level", "normal"),
            raw=payload,
        )

    async def _set_cached(self, key: str, response: LLMResponse) -> None:
        """Grava a resposta no cache com o TTL configurado."""
        if self._redis is None or settings.llm_cache_ttl_seconds <= 0:
            return
        # Handoff e ações com efeito colateral não podem ser reaproveitados.
        if response.human_handoff_needed or response.actions:
            return
        try:
            await self._redis.setex(
                key, settings.llm_cache_ttl_seconds, to_json(response.to_dict())
            )
        except Exception as exc:  # noqa: BLE001 - cache é best-effort
            logger.debug("Falha ao gravar cache do LLM", error=str(exc))

    async def health_check(self) -> dict[str, Any]:
        """Verifica a disponibilidade do provedor de LLM."""
        circuit = llm_circuit.snapshot()
        if not settings.openai_api_key:
            return {"status": "unconfigured", "circuit": circuit}
        if circuit["state"] == "open":
            return {"status": "degraded", "circuit": circuit}

        try:
            await self.call_llm(
                [{"role": "user", "content": "ping"}], max_tokens=5, temperature=0.0
            )
            return {"status": "healthy", "circuit": llm_circuit.snapshot()}
        except LLMError as exc:
            return {"status": "unhealthy", "error": exc.message, "circuit": llm_circuit.snapshot()}
