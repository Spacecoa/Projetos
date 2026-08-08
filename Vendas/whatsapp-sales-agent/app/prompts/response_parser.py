"""Parsing e validação da resposta estruturada do LLM.

O modelo é instruído a devolver JSON puro, mas na prática às vezes envolve a
resposta em markdown, adiciona texto explicativo ou usa nomes de campo em
português. Este módulo normaliza tudo isso e garante um objeto sempre válido —
o pipeline de atendimento nunca deve quebrar por causa de formatação.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.core.logging import logger
from app.utils.constants import MAX_PRODUCTS_TO_SHOW, ConversationState
from app.utils.helpers import extract_json_block, parse_uuid

#: Ações que o orquestrador sabe executar.
KNOWN_ACTIONS: frozenset[str] = frozenset(
    {
        "search_catalog",
        "show_products",
        "add_to_cart",
        "remove_from_cart",
        "clear_cart",
        "calculate_shipping",
        "create_order",
        "create_payment",
        "check_payment",
        "track_order",
        "request_address",
        "request_human",
        "close_conversation",
    }
)

#: Aliases aceitos para os campos (o modelo às vezes responde em português).
_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "message": ("message", "mensagem", "resposta", "reply", "text"),
    "actions": ("actions", "acoes", "ações", "acao"),
    "products_to_show": (
        "products_to_show",
        "produtos",
        "produtos_para_mostrar",
        "products",
    ),
    "questions_to_ask": (
        "questions_to_ask",
        "perguntas",
        "perguntas_para_fazer",
        "questions",
    ),
    "state_transition": (
        "state_transition",
        "transicao_estado",
        "próximo_estado",
        "proximo_estado",
        "next_state",
        "state",
    ),
    "human_handoff_needed": (
        "human_handoff_needed",
        "handoff",
        "precisa_humano",
        "human_handoff",
    ),
    "urgency_level": ("urgency_level", "urgencia", "urgência", "urgency"),
}

_VALID_URGENCY: frozenset[str] = frozenset({"low", "normal", "high"})

_URGENCY_ALIASES: dict[str, str] = {
    "baixa": "low",
    "baixo": "low",
    "media": "normal",
    "média": "normal",
    "medio": "normal",
    "normal": "normal",
    "alta": "high",
    "alto": "high",
    "urgente": "high",
    "critical": "high",
}


@dataclass(slots=True)
class LLMResponse:
    """Resposta estruturada e validada do agente."""

    message: str
    actions: list[str] = field(default_factory=list)
    products_to_show: list[str] = field(default_factory=list)
    questions_to_ask: list[str] = field(default_factory=list)
    state_transition: ConversationState | None = None
    human_handoff_needed: bool = False
    urgency_level: str = "normal"
    raw: dict[str, Any] = field(default_factory=dict)
    from_fallback: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serializa a resposta (usado em logs e na API de admin)."""
        return {
            "message": self.message,
            "actions": self.actions,
            "products_to_show": self.products_to_show,
            "questions_to_ask": self.questions_to_ask,
            "state_transition": (self.state_transition.value if self.state_transition else None),
            "human_handoff_needed": self.human_handoff_needed,
            "urgency_level": self.urgency_level,
            "from_fallback": self.from_fallback,
        }

    def has_action(self, action: str) -> bool:
        """Indica se uma ação foi solicitada pelo modelo."""
        return action in self.actions


def _pick(payload: dict[str, Any], canonical: str) -> Any:
    """Busca um campo no payload considerando os aliases conhecidos."""
    for alias in _FIELD_ALIASES[canonical]:
        if alias in payload:
            return payload[alias]
    # Busca case-insensitive como último recurso.
    lowered = {str(key).lower(): value for key, value in payload.items()}
    for alias in _FIELD_ALIASES[canonical]:
        if alias in lowered:
            return lowered[alias]
    return None


def _as_string_list(value: Any, *, limit: int | None = None) -> list[str]:
    """Converte um valor arbitrário em lista de strings não vazias."""
    if value is None:
        return []
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list | tuple | set):
        items = [str(item) for item in value]
    else:
        return []

    cleaned = [item.strip() for item in items if str(item).strip()]
    return cleaned[:limit] if limit else cleaned


def _as_bool(value: Any) -> bool:
    """Interpreta valores booleanos vindos como string ou número."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "sim", "yes", "y", "verdadeiro"}
    return False


def parse_llm_response(raw_text: str | None, *, fallback_message: str | None = None) -> LLMResponse:
    """Extrai e valida a resposta estruturada do LLM.

    Args:
        raw_text: Texto bruto devolvido pelo modelo.
        fallback_message: Mensagem a usar quando o JSON é irrecuperável.

    Returns:
        Uma :class:`LLMResponse` sempre utilizável. Quando o parsing falha
        completamente, o texto bruto vira a mensagem (é melhor entregar a
        resposta em prosa do que ficar mudo diante do cliente).
    """
    if not raw_text or not raw_text.strip():
        logger.warning("Resposta vazia do LLM")
        return LLMResponse(
            message=fallback_message or "Desculpe, não consegui processar. Pode repetir?",
            human_handoff_needed=True,
            from_fallback=True,
        )

    payload: dict[str, Any] | None = None
    json_block = extract_json_block(raw_text)
    if json_block:
        try:
            candidate = json.loads(json_block)
            if isinstance(candidate, dict):
                payload = candidate
        except json.JSONDecodeError as exc:
            logger.warning("JSON do LLM inválido", error=str(exc), sample=json_block[:200])

    if payload is None:
        # O modelo respondeu em prosa: aproveita o texto como mensagem.
        text = raw_text.strip()
        logger.info("Resposta do LLM sem JSON; usando texto puro", length=len(text))
        return LLMResponse(
            message=text[:1000],
            raw={"text": text},
            from_fallback=True,
        )

    message = _pick(payload, "message")
    if not isinstance(message, str) or not message.strip():
        message = fallback_message or "Como posso te ajudar?"

    response = LLMResponse(
        message=message.strip(),
        actions=[
            action
            for action in _as_string_list(_pick(payload, "actions"))
            if action in KNOWN_ACTIONS
        ],
        products_to_show=_normalize_product_ids(_pick(payload, "products_to_show")),
        questions_to_ask=_as_string_list(_pick(payload, "questions_to_ask"), limit=2),
        state_transition=_normalize_state(_pick(payload, "state_transition")),
        human_handoff_needed=_as_bool(_pick(payload, "human_handoff_needed")),
        urgency_level=_normalize_urgency(_pick(payload, "urgency_level")),
        raw=payload,
    )

    unknown = set(_as_string_list(_pick(payload, "actions"))) - KNOWN_ACTIONS
    if unknown:
        logger.warning("LLM solicitou ações desconhecidas", actions=sorted(unknown))

    return response


def _normalize_product_ids(value: Any) -> list[str]:
    """Mantém apenas UUIDs válidos, limitados ao máximo exibível."""
    candidates = _as_string_list(value)
    valid = [item for item in candidates if parse_uuid(item) is not None]
    if len(valid) != len(candidates):
        logger.debug(
            "IDs de produto inválidos descartados", descartados=len(candidates) - len(valid)
        )
    return valid[:MAX_PRODUCTS_TO_SHOW]


def _normalize_state(value: Any) -> ConversationState | None:
    """Converte a transição sugerida em :class:`ConversationState`."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"", "null", "none", "nenhum", "mesmo", "same"}:
        return None
    try:
        return ConversationState(text)
    except ValueError:
        logger.warning("Estado sugerido pelo LLM é inválido", state=text)
        return None


def _normalize_urgency(value: Any) -> str:
    """Normaliza o nível de urgência para ``low``/``normal``/``high``."""
    if value is None:
        return "normal"
    text = str(value).strip().lower()
    if text in _VALID_URGENCY:
        return text
    return _URGENCY_ALIASES.get(text, "normal")


# ---------------------------------------------------------------------------
# Respostas pré-programadas (fallback quando o LLM está indisponível)
# ---------------------------------------------------------------------------

#: Uma resposta segura por estado da FSM. Nunca cita preço nem estoque.
FALLBACK_RESPONSES: dict[ConversationState, str] = {
    ConversationState.GREETING: ("Oi! 😊 Bem-vindo(a)! Me conta: o que você está procurando hoje?"),
    ConversationState.NEED_IDENTIFICATION: (
        "Pra eu te ajudar direitinho, me diz qual produto ou categoria você procura?"
    ),
    ConversationState.PRESENTING_OPTIONS: (
        "Estou organizando as melhores opções pra você. "
        "Quer que eu foque em algum modelo ou faixa de preço específica?"
    ),
    ConversationState.ANSWERING_QUESTIONS: (
        "Boa pergunta! Vou confirmar essa informação e já te retorno. "
        "Enquanto isso, posso te ajudar com mais alguma coisa?"
    ),
    ConversationState.CART_REVIEW: (
        "Seu carrinho está salvo aqui. Quer finalizar o pedido ou incluir mais algum item?"
    ),
    ConversationState.CHECKOUT: ("Vamos finalizar! Me confirma o CEP de entrega, por favor?"),
    ConversationState.PAYMENT_PENDING: (
        "Seu pedido está aguardando o pagamento. "
        "Quer que eu reenvie o link ou prefere outra forma de pagamento?"
    ),
    ConversationState.ORDER_CONFIRMED: (
        "Pedido confirmado! 🎉 Assim que ele for despachado eu te envio o rastreio."
    ),
    ConversationState.POST_SALE: (
        "Espero que tenha gostado! Se precisar de qualquer coisa, é só chamar. 😊"
    ),
    ConversationState.HUMAN_HANDOFF: (
        "Já chamei um atendente da equipe pra te ajudar. Um instantinho!"
    ),
}


def build_fallback_response(state: ConversationState, *, handoff: bool = False) -> LLMResponse:
    """Monta a resposta pré-programada de um estado.

    Args:
        state: Estado atual da conversa.
        handoff: Se ``True``, marca a resposta como necessitando de humano.

    Returns:
        Uma :class:`LLMResponse` marcada com ``from_fallback=True``.
    """
    message = FALLBACK_RESPONSES.get(
        state, "Estou com uma instabilidade momentânea. Pode repetir, por favor?"
    )
    return LLMResponse(
        message=message,
        human_handoff_needed=handoff,
        urgency_level="high" if handoff else "normal",
        from_fallback=True,
    )
