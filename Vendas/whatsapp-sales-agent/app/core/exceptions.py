"""Exceções customizadas da aplicação.

Todas herdam de :class:`AppException`, que carrega status HTTP, código de erro
legível por máquina e detalhes serializáveis. Os handlers registrados em
``app.main`` convertem essas exceções em respostas JSON consistentes.
"""

from __future__ import annotations

from typing import Any


class AppException(Exception):
    """Exceção base da aplicação.

    Attributes:
        message: Mensagem legível por humanos.
        status_code: Status HTTP correspondente.
        error_code: Código estável usado por clientes da API.
        details: Informações auxiliares (sempre serializáveis em JSON).
    """

    status_code: int = 500
    error_code: str = "internal_error"

    def __init__(
        self,
        message: str = "Erro interno do servidor",
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        """Representação serializável usada no corpo da resposta HTTP."""
        return {
            "error": self.error_code,
            "message": self.message,
            "details": self.details,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug
        return f"<{type(self).__name__} {self.error_code}: {self.message}>"


# ---------------------------------------------------------------------------
# 4xx — erros do cliente
# ---------------------------------------------------------------------------


class ValidationError(AppException):
    """Dado de entrada inválido segundo as regras de negócio."""

    status_code = 422
    error_code = "validation_error"


class NotFoundError(AppException):
    """Recurso inexistente ou fora do escopo do tenant."""

    status_code = 404
    error_code = "not_found"

    def __init__(self, resource: str = "Recurso", identifier: Any = None) -> None:
        message = f"{resource} não encontrado"
        if identifier is not None:
            message = f"{resource} '{identifier}' não encontrado"
        super().__init__(message, details={"resource": resource, "id": str(identifier)})


class ConflictError(AppException):
    """Violação de unicidade ou estado incompatível com a operação."""

    status_code = 409
    error_code = "conflict"


class AuthenticationError(AppException):
    """Credenciais ausentes, inválidas ou token expirado."""

    status_code = 401
    error_code = "authentication_error"

    def __init__(self, message: str = "Credenciais inválidas") -> None:
        super().__init__(message)


class AuthorizationError(AppException):
    """Usuário autenticado sem permissão para a operação."""

    status_code = 403
    error_code = "authorization_error"

    def __init__(self, message: str = "Permissão insuficiente para esta operação") -> None:
        super().__init__(message)


class RateLimitError(AppException):
    """Limite de requisições excedido."""

    status_code = 429
    error_code = "rate_limit_exceeded"

    def __init__(self, message: str = "Limite de requisições excedido", retry_after: int = 60):
        super().__init__(message, details={"retry_after": retry_after})
        self.retry_after = retry_after


class WebhookSignatureError(AppException):
    """Assinatura de webhook ausente ou inválida."""

    status_code = 401
    error_code = "invalid_webhook_signature"

    def __init__(self, provider: str = "desconhecido") -> None:
        super().__init__(
            f"Assinatura inválida no webhook de {provider}", details={"provider": provider}
        )


class PromptInjectionError(AppException):
    """Entrada do usuário com tentativa de manipulação do prompt."""

    status_code = 400
    error_code = "prompt_injection_detected"


# ---------------------------------------------------------------------------
# Regras de negócio
# ---------------------------------------------------------------------------


class BusinessRuleError(AppException):
    """Operação recusada por uma regra de negócio."""

    status_code = 400
    error_code = "business_rule_violation"


class OutOfStockError(BusinessRuleError):
    """Estoque insuficiente para o produto solicitado."""

    error_code = "out_of_stock"

    def __init__(self, product_name: str, requested: int = 0, available: int = 0) -> None:
        super().__init__(
            f"Estoque insuficiente para '{product_name}': "
            f"solicitado {requested}, disponível {available}",
            details={
                "product": product_name,
                "requested": requested,
                "available": available,
            },
        )


class InvalidStateTransitionError(BusinessRuleError):
    """Transição não permitida pela máquina de estados da conversa."""

    error_code = "invalid_state_transition"

    def __init__(self, current: str, target: str) -> None:
        super().__init__(
            f"Transição de estado inválida: {current} -> {target}",
            details={"from": current, "to": target},
        )


class OrderNotEditableError(BusinessRuleError):
    """Tentativa de alterar um pedido já fechado."""

    error_code = "order_not_editable"

    def __init__(self, order_number: str, status: str) -> None:
        super().__init__(
            f"Pedido {order_number} não pode ser alterado no status '{status}'",
            details={"order_number": order_number, "status": status},
        )


# ---------------------------------------------------------------------------
# Integrações externas
# ---------------------------------------------------------------------------


class ExternalServiceError(AppException):
    """Falha ao chamar um serviço externo."""

    status_code = 502
    error_code = "external_service_error"

    def __init__(
        self,
        service: str,
        message: str | None = None,
        *,
        status_code: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message or f"Falha ao comunicar com o serviço externo: {service}",
            details={
                "service": service,
                "upstream_status": status_code,
                "payload": payload or {},
            },
        )
        self.service = service


class LLMError(ExternalServiceError):
    """Falha na chamada ao provedor de LLM."""

    error_code = "llm_error"

    def __init__(self, message: str = "Falha ao gerar resposta com o LLM", **kwargs: Any) -> None:
        super().__init__("openai", message, **kwargs)


class LLMParseError(LLMError):
    """Resposta do LLM não pôde ser interpretada como JSON estruturado."""

    error_code = "llm_parse_error"


class WhatsAppError(ExternalServiceError):
    """Falha no envio/recebimento de mensagens do WhatsApp."""

    error_code = "whatsapp_error"

    def __init__(self, message: str = "Falha na integração com o WhatsApp", **kwargs: Any) -> None:
        super().__init__("whatsapp", message, **kwargs)


class PaymentError(ExternalServiceError):
    """Falha no processamento de pagamento."""

    error_code = "payment_error"

    def __init__(self, message: str = "Falha ao processar o pagamento", **kwargs: Any) -> None:
        super().__init__("payment", message, **kwargs)


class ShippingError(ExternalServiceError):
    """Falha na cotação ou rastreio de frete."""

    error_code = "shipping_error"

    def __init__(self, message: str = "Falha ao calcular o frete", **kwargs: Any) -> None:
        super().__init__("shipping", message, **kwargs)


class CircuitBreakerOpenError(ExternalServiceError):
    """Circuito aberto: chamadas ao serviço estão temporariamente bloqueadas."""

    status_code = 503
    error_code = "circuit_breaker_open"

    def __init__(self, service: str, retry_after: int = 60) -> None:
        super().__init__(
            service,
            f"Circuito aberto para '{service}'; nova tentativa em {retry_after}s",
        )
        self.details["retry_after"] = retry_after
        self.retry_after = retry_after
