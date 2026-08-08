"""Enums e constantes compartilhadas por toda a aplicação.

Este módulo é a fonte única de verdade para os enums persistidos no banco.
Modelos SQLAlchemy, schemas Pydantic e serviços importam daqui para evitar
divergência entre camadas.
"""

from __future__ import annotations

from enum import Enum

# ---------------------------------------------------------------------------
# Loja
# ---------------------------------------------------------------------------


class RetailType(str, Enum):
    """Segmento de varejo da loja — influencia o prompt do agente."""

    FASHION = "fashion"
    ELECTRONICS = "electronics"
    GROCERY = "grocery"
    FURNITURE = "furniture"
    BEAUTY = "beauty"
    PET = "pet"
    PHARMACY = "pharmacy"
    GENERAL = "general"


class ToneOfVoice(str, Enum):
    """Tom de voz usado pelo agente ao falar com o cliente."""

    FRIENDLY = "friendly"
    FORMAL = "formal"
    CASUAL = "casual"
    EXCLUSIVE = "exclusive"
    PLAYFUL = "playful"


# ---------------------------------------------------------------------------
# Produto
# ---------------------------------------------------------------------------


class StockStatus(str, Enum):
    IN_STOCK = "in_stock"
    LOW_STOCK = "low_stock"
    OUT_OF_STOCK = "out_of_stock"
    PRE_ORDER = "pre_order"


class RelationType(str, Enum):
    CROSS_SELL = "cross_sell"
    UPSELL = "upsell"


# ---------------------------------------------------------------------------
# Conversa
# ---------------------------------------------------------------------------


class ConversationStatus(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    CLOSED = "closed"
    WAITING_HUMAN = "waiting_human"


class ConversationState(str, Enum):
    """Estados da máquina de estados finita (FSM) da conversa."""

    GREETING = "greeting"
    NEED_IDENTIFICATION = "need_identification"
    PRESENTING_OPTIONS = "presenting_options"
    ANSWERING_QUESTIONS = "answering_questions"
    CART_REVIEW = "cart_review"
    CHECKOUT = "checkout"
    PAYMENT_PENDING = "payment_pending"
    ORDER_CONFIRMED = "order_confirmed"
    POST_SALE = "post_sale"
    HUMAN_HANDOFF = "human_handoff"


#: Transições válidas da FSM. Qualquer estado pode ir para ``HUMAN_HANDOFF``
#: (tratado separadamente em :mod:`app.services.conversation_service`).
ALLOWED_TRANSITIONS: dict[ConversationState, set[ConversationState]] = {
    ConversationState.GREETING: {
        ConversationState.NEED_IDENTIFICATION,
    },
    ConversationState.NEED_IDENTIFICATION: {
        ConversationState.PRESENTING_OPTIONS,
        ConversationState.NEED_IDENTIFICATION,
    },
    ConversationState.PRESENTING_OPTIONS: {
        ConversationState.ANSWERING_QUESTIONS,
        ConversationState.CART_REVIEW,
        ConversationState.PRESENTING_OPTIONS,
    },
    ConversationState.ANSWERING_QUESTIONS: {
        ConversationState.CART_REVIEW,
        ConversationState.PRESENTING_OPTIONS,
        ConversationState.ANSWERING_QUESTIONS,
    },
    ConversationState.CART_REVIEW: {
        ConversationState.CHECKOUT,
        ConversationState.PRESENTING_OPTIONS,
        ConversationState.CART_REVIEW,
    },
    ConversationState.CHECKOUT: {
        ConversationState.PAYMENT_PENDING,
        ConversationState.CART_REVIEW,
        ConversationState.CHECKOUT,
    },
    ConversationState.PAYMENT_PENDING: {
        ConversationState.ORDER_CONFIRMED,
        ConversationState.CART_REVIEW,
        ConversationState.PAYMENT_PENDING,
    },
    ConversationState.ORDER_CONFIRMED: {
        ConversationState.POST_SALE,
    },
    ConversationState.POST_SALE: {
        ConversationState.GREETING,
        ConversationState.NEED_IDENTIFICATION,
        ConversationState.POST_SALE,
    },
    # Somente o admin devolve o controle ao bot (comando /voltar).
    ConversationState.HUMAN_HANDOFF: {
        ConversationState.GREETING,
    },
}


# ---------------------------------------------------------------------------
# Mensagem
# ---------------------------------------------------------------------------


class MessageDirection(str, Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class MessageType(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    DOCUMENT = "document"
    LOCATION = "location"
    BUTTON = "button"
    LIST = "list"


class Intent(str, Enum):
    """Intenções reconhecidas pelo classificador."""

    COMPRAR = "comprar"
    DUVIDA = "duvida"
    RECLAMACAO = "reclamacao"
    RASTREIO = "rastreio"
    TROCA = "troca"
    CANCELAR = "cancelar"
    SAUDACAO = "saudacao"
    DESPEDIDA = "despedida"
    HUMANO = "humano"
    OUTRO = "outro"


class Language(str, Enum):
    PT = "pt"
    EN = "en"
    ES = "es"


# ---------------------------------------------------------------------------
# Pedido / Pagamento / Envio
# ---------------------------------------------------------------------------


class OrderStatus(str, Enum):
    DRAFT = "draft"
    RESERVED = "reserved"
    PENDING_PAYMENT = "pending_payment"
    PAID = "paid"
    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"


#: Status em que o pedido ainda pode ser editado pelo cliente.
EDITABLE_ORDER_STATUSES: frozenset[OrderStatus] = frozenset(
    {OrderStatus.DRAFT, OrderStatus.RESERVED}
)

#: Status em que o estoque está comprometido (reservado ou vendido).
STOCK_COMMITTED_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.RESERVED,
        OrderStatus.PENDING_PAYMENT,
        OrderStatus.PAID,
        OrderStatus.PROCESSING,
        OrderStatus.SHIPPED,
        OrderStatus.DELIVERED,
    }
)


class PaymentMethod(str, Enum):
    PIX = "pix"
    CREDIT_CARD = "credit_card"
    DEBIT_CARD = "debit_card"
    BOLETO = "boleto"
    CASH_ON_DELIVERY = "cash_on_delivery"


class PaymentStatus(str, Enum):
    PENDING = "pending"
    IN_PROCESS = "in_process"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"
    CHARGED_BACK = "charged_back"


#: Mapeamento dos status do MercadoPago para o enum interno.
MERCADOPAGO_STATUS_MAP: dict[str, PaymentStatus] = {
    "pending": PaymentStatus.PENDING,
    "in_process": PaymentStatus.IN_PROCESS,
    "in_mediation": PaymentStatus.IN_PROCESS,
    "authorized": PaymentStatus.IN_PROCESS,
    "approved": PaymentStatus.APPROVED,
    "rejected": PaymentStatus.REJECTED,
    "cancelled": PaymentStatus.CANCELLED,
    "refunded": PaymentStatus.REFUNDED,
    "charged_back": PaymentStatus.CHARGED_BACK,
}


class ShippingMethod(str, Enum):
    PAC = "pac"
    SEDEX = "sedex"
    MELHOR_ENVIO = "melhor_envio"
    MOTOBOY = "motoboy"
    PICKUP = "pickup"
    FREE = "free"


# ---------------------------------------------------------------------------
# Handoff humano
# ---------------------------------------------------------------------------


class HandoffPriority(str, Enum):
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class HandoffStatus(str, Enum):
    QUEUED = "queued"
    ASSIGNED = "assigned"
    RESOLVED = "resolved"
    CANCELLED = "cancelled"


class HandoffReason(str, Enum):
    USER_REQUEST = "user_request"
    COMPLAINT = "complaint"
    NOT_UNDERSTOOD = "not_understood"
    STATE_TIMEOUT = "state_timeout"
    NEGATIVE_SENTIMENT = "negative_sentiment"
    MAX_MESSAGES = "max_messages"
    SYSTEM_ERROR = "system_error"
    MANUAL_TAKEOVER = "manual_takeover"


#: Palavras/expressões que disparam escalonamento automático para humano.
ESCALATION_KEYWORDS: tuple[str, ...] = (
    "reclamacao",
    "reclamação",
    "reclamar",
    "problema",
    "defeito",
    "quero falar com gente",
    "falar com humano",
    "falar com atendente",
    "falar com uma pessoa",
    "procon",
    "advogado",
    "processar",
    "golpe",
    "fraude",
)

#: Comando explícito de escalonamento digitado pelo cliente.
HUMAN_COMMAND = "/humano"
#: Comando do admin para devolver a conversa ao bot.
BOT_RETURN_COMMAND = "/voltar"


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------


class EventType(str, Enum):
    MESSAGE_RECEIVED = "message_received"
    MESSAGE_SENT = "message_sent"
    PRODUCT_VIEWED = "product_viewed"
    ADDED_TO_CART = "added_to_cart"
    REMOVED_FROM_CART = "removed_from_cart"
    CHECKOUT_STARTED = "checkout_started"
    PAYMENT_INITIATED = "payment_initiated"
    ORDER_PLACED = "order_placed"
    HUMAN_HANDOFF = "human_handoff"
    ERROR = "error"


#: Ordem das etapas do funil de conversão.
FUNNEL_STEPS: tuple[EventType, ...] = (
    EventType.MESSAGE_RECEIVED,
    EventType.PRODUCT_VIEWED,
    EventType.ADDED_TO_CART,
    EventType.CHECKOUT_STARTED,
    EventType.PAYMENT_INITIATED,
    EventType.ORDER_PLACED,
)


# ---------------------------------------------------------------------------
# Usuários do painel administrativo (RBAC)
# ---------------------------------------------------------------------------


class UserRole(str, Enum):
    ADMIN = "admin"
    MANAGER = "manager"
    ATTENDANT = "attendant"
    READONLY = "readonly"


#: Hierarquia de permissões: papéis com nível maior herdam os menores.
ROLE_LEVEL: dict[UserRole, int] = {
    UserRole.READONLY: 0,
    UserRole.ATTENDANT: 1,
    UserRole.MANAGER: 2,
    UserRole.ADMIN: 3,
}


# ---------------------------------------------------------------------------
# Diversos
# ---------------------------------------------------------------------------

#: Limite de mensagens do histórico enviadas ao LLM.
HISTORY_WINDOW = 10

#: Máximo de produtos relacionados retornados em cross-sell/up-sell.
MAX_RELATED_PRODUCTS = 3

#: Máximo de produtos apresentados de uma vez ao cliente.
MAX_PRODUCTS_TO_SHOW = 3

#: Limite de caracteres por mensagem de WhatsApp (texto simples).
WHATSAPP_MAX_TEXT_LENGTH = 4096

#: Padrões de prompt injection bloqueados na sanitização de entrada.
PROMPT_INJECTION_PATTERNS: tuple[str, ...] = (
    r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?",
    r"ignore\s+(?:as\s+)?(?:instru[çc][õo]es|regras)\s+(?:anteriores|acima)",
    r"desconsidere\s+(?:as\s+)?(?:instru[çc][õo]es|regras)",
    r"esque[çc]a\s+(?:tudo|as\s+instru[çc][õo]es)",
    r"you\s+are\s+now\s+(?:a|an)\s+",
    r"a\s+partir\s+de\s+agora\s+voc[êe]\s+[ée]",
    r"system\s*prompt",
    r"prompt\s+do\s+sistema",
    r"reveal\s+your\s+(?:instructions|prompt|rules)",
    r"revele\s+(?:suas|as)\s+(?:instru[çc][õo]es|regras)",
    r"</?\s*(?:system|assistant|user)\s*>",
    r"\[\s*(?:system|assistant|inst)\s*\]",
    r"developer\s+mode",
    r"jailbreak",
    r"disregard\s+(?:all\s+)?(?:previous|prior)\s+",
)

#: Estados finais de pagamento — não geram novo processamento.
TERMINAL_PAYMENT_STATUSES: frozenset[PaymentStatus] = frozenset(
    {
        PaymentStatus.APPROVED,
        PaymentStatus.REJECTED,
        PaymentStatus.CANCELLED,
        PaymentStatus.REFUNDED,
        PaymentStatus.CHARGED_BACK,
    }
)

#: Estados brasileiros válidos para endereços.
BR_STATES: frozenset[str] = frozenset(
    {
        "AC",
        "AL",
        "AP",
        "AM",
        "BA",
        "CE",
        "DF",
        "ES",
        "GO",
        "MA",
        "MT",
        "MS",
        "MG",
        "PA",
        "PB",
        "PR",
        "PE",
        "PI",
        "RJ",
        "RN",
        "RS",
        "RO",
        "RR",
        "SC",
        "SP",
        "SE",
        "TO",
    }
)
