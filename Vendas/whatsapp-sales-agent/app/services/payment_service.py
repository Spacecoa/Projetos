"""Integração de pagamentos com o MercadoPago (Pix, cartão e boleto).

Dados de cartão nunca trafegam por aqui em claro: o serviço só aceita o
``card_token`` gerado no front pelo SDK do provedor, e nada relacionado a
cartão é registrado em log.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx

from app.config import settings
from app.core.circuit_breaker import CircuitBreaker
from app.core.exceptions import PaymentError, ValidationError
from app.core.logging import logger
from app.utils.constants import (
    MERCADOPAGO_STATUS_MAP,
    PaymentMethod,
    PaymentStatus,
)
from app.utils.validators import normalize_cpf, validate_email

if TYPE_CHECKING:
    from app.models.order import Order

payment_circuit = CircuitBreaker(
    "mercadopago",
    failure_threshold=4,
    recovery_timeout=60,
    expected_exceptions=(httpx.HTTPError, PaymentError),
)

#: E-mail usado quando o cliente não informou o seu (o MP exige o campo).
_PLACEHOLDER_EMAIL = "cliente@semrepasse.com.br"


@dataclass(slots=True)
class PaymentResult:
    """Retorno normalizado de uma criação/consulta de pagamento."""

    success: bool
    external_id: str | None = None
    status: PaymentStatus = PaymentStatus.PENDING
    method: PaymentMethod | None = None
    amount: Decimal = Decimal("0")
    payment_url: str | None = None
    qr_code: str | None = None
    qr_code_base64: str | None = None
    barcode: str | None = None
    expires_at: datetime | None = None
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialização segura — nunca inclui o payload bruto do provedor."""
        return {
            "success": self.success,
            "external_id": self.external_id,
            "status": self.status.value,
            "method": self.method.value if self.method else None,
            "amount": float(self.amount),
            "payment_url": self.payment_url,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "error": self.error,
        }


class PaymentService:
    """Cliente do provedor de pagamentos."""

    def __init__(self, *, client: httpx.AsyncClient | None = None) -> None:
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=5.0))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> PaymentService:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ---------------------------------------------------------------- Pix
    async def create_pix_payment(
        self,
        order: Order,
        *,
        payer_email: str | None = None,
        payer_name: str | None = None,
        payer_cpf: str | None = None,
        expiration_minutes: int | None = None,
    ) -> PaymentResult:
        """Cria uma cobrança Pix com QR Code e copia-e-cola.

        Args:
            order: Pedido a cobrar.
            payer_email: E-mail do pagador.
            payer_name: Nome completo do pagador.
            payer_cpf: CPF do pagador (obrigatório para Pix no MP).
            expiration_minutes: Validade da cobrança; padrão da config.

        Returns:
            :class:`PaymentResult` com o QR Code e a data de expiração.
        """
        self._validate_amount(order.total)

        minutes = expiration_minutes or settings.payment_pix_expiration_minutes
        expires_at = datetime.now(UTC) + timedelta(minutes=minutes)

        payload: dict[str, Any] = {
            "transaction_amount": float(order.total),
            "payment_method_id": "pix",
            "description": f"Pedido {order.formatted_number}",
            "external_reference": str(order.id),
            "date_of_expiration": expires_at.isoformat(),
            "payer": self._build_payer(payer_email, payer_name, payer_cpf),
        }
        if settings.mercadopago_webhook_secret:
            payload["notification_url"] = self._notification_url()

        try:
            data = await payment_circuit.call(
                self._request, "POST", "/v1/payments", payload, str(order.id)
            )
        except PaymentError as exc:
            logger.error("Falha ao criar Pix", order=order.formatted_number, error=exc.message)
            return PaymentResult(success=False, method=PaymentMethod.PIX, error=exc.message)

        transaction = (data.get("point_of_interaction") or {}).get("transaction_data") or {}
        result = PaymentResult(
            success=True,
            external_id=str(data.get("id")),
            status=self._map_status(data.get("status")),
            method=PaymentMethod.PIX,
            amount=Decimal(str(data.get("transaction_amount", order.total))),
            qr_code=transaction.get("qr_code"),
            qr_code_base64=transaction.get("qr_code_base64"),
            payment_url=transaction.get("ticket_url"),
            expires_at=expires_at,
            raw=data,
        )
        logger.info(
            "Pix criado",
            order=order.formatted_number,
            payment_id=result.external_id,
            amount=float(result.amount),
        )
        return result

    # ------------------------------------------------------------- cartão
    async def create_card_payment(
        self,
        order: Order,
        *,
        card_token: str,
        installments: int = 1,
        payment_method_id: str | None = None,
        issuer_id: str | None = None,
        payer_email: str | None = None,
        payer_cpf: str | None = None,
    ) -> PaymentResult:
        """Cobra no cartão usando um token gerado no cliente.

        Args:
            order: Pedido a cobrar.
            card_token: Token do cartão (nunca o número).
            installments: Número de parcelas.
            payment_method_id: Bandeira (``visa``, ``master``…).
            issuer_id: Emissor, quando exigido pelo provedor.
            payer_email: E-mail do pagador.
            payer_cpf: CPF do pagador.

        Raises:
            ValidationError: Token ausente ou parcelas fora do intervalo.
        """
        self._validate_amount(order.total)
        if not card_token:
            raise ValidationError("card_token é obrigatório para pagamento com cartão")
        if not 1 <= installments <= 24:
            raise ValidationError("Número de parcelas deve estar entre 1 e 24")

        payload: dict[str, Any] = {
            "transaction_amount": float(order.total),
            "token": card_token,
            "installments": installments,
            "description": f"Pedido {order.formatted_number}",
            "external_reference": str(order.id),
            "payer": self._build_payer(payer_email, None, payer_cpf),
            "capture": True,
        }
        if payment_method_id:
            payload["payment_method_id"] = payment_method_id
        if issuer_id:
            payload["issuer_id"] = issuer_id
        if settings.mercadopago_webhook_secret:
            payload["notification_url"] = self._notification_url()

        try:
            data = await payment_circuit.call(
                self._request, "POST", "/v1/payments", payload, str(order.id)
            )
        except PaymentError as exc:
            logger.error(
                "Falha no pagamento com cartão",
                order=order.formatted_number,
                error=exc.message,
            )
            return PaymentResult(success=False, method=PaymentMethod.CREDIT_CARD, error=exc.message)

        status = self._map_status(data.get("status"))
        result = PaymentResult(
            success=status in {PaymentStatus.APPROVED, PaymentStatus.IN_PROCESS},
            external_id=str(data.get("id")),
            status=status,
            method=PaymentMethod.CREDIT_CARD,
            amount=Decimal(str(data.get("transaction_amount", order.total))),
            raw=data,
        )
        if not result.success:
            result.error = self._describe_rejection(data.get("status_detail"))

        # Nada de dados de cartão no log — apenas identificadores e status.
        logger.info(
            "Pagamento com cartão processado",
            order=order.formatted_number,
            payment_id=result.external_id,
            status=status.value,
            installments=installments,
        )
        return result

    # ------------------------------------------------------------- boleto
    async def create_boleto_payment(
        self,
        order: Order,
        *,
        payer_email: str | None = None,
        payer_name: str | None = None,
        payer_cpf: str | None = None,
        address: dict[str, Any] | None = None,
    ) -> PaymentResult:
        """Gera um boleto bancário.

        Raises:
            ValidationError: CPF ausente ou inválido (exigido para boleto).
        """
        self._validate_amount(order.total)

        cpf = normalize_cpf(payer_cpf)
        if not cpf:
            raise ValidationError("CPF válido é obrigatório para emissão de boleto")

        expires_at = datetime.now(UTC) + timedelta(days=settings.payment_boleto_expiration_days)
        payer = self._build_payer(payer_email, payer_name, cpf)
        if address:
            payer["address"] = {
                "zip_code": str(address.get("zipcode", "")),
                "street_name": str(address.get("street", "")),
                "street_number": str(address.get("number", "")),
                "neighborhood": str(address.get("district", "")),
                "city": str(address.get("city", "")),
                "federal_unit": str(address.get("state", "")),
            }

        payload: dict[str, Any] = {
            "transaction_amount": float(order.total),
            "payment_method_id": "bolbradesco",
            "description": f"Pedido {order.formatted_number}",
            "external_reference": str(order.id),
            "date_of_expiration": expires_at.isoformat(),
            "payer": payer,
        }
        if settings.mercadopago_webhook_secret:
            payload["notification_url"] = self._notification_url()

        try:
            data = await payment_circuit.call(
                self._request, "POST", "/v1/payments", payload, str(order.id)
            )
        except PaymentError as exc:
            logger.error("Falha ao gerar boleto", order=order.formatted_number, error=exc.message)
            return PaymentResult(success=False, method=PaymentMethod.BOLETO, error=exc.message)

        transaction = data.get("transaction_details") or {}
        barcode = (data.get("barcode") or {}).get("content")
        return PaymentResult(
            success=True,
            external_id=str(data.get("id")),
            status=self._map_status(data.get("status")),
            method=PaymentMethod.BOLETO,
            amount=Decimal(str(data.get("transaction_amount", order.total))),
            payment_url=transaction.get("external_resource_url"),
            barcode=barcode,
            expires_at=expires_at,
            raw=data,
        )

    # ------------------------------------------------------------ consulta
    async def check_payment_status(self, payment_id: str) -> PaymentResult:
        """Consulta a situação atual de um pagamento."""
        if not payment_id:
            return PaymentResult(success=False, error="payment_id não informado")

        try:
            data = await payment_circuit.call(
                self._request, "GET", f"/v1/payments/{payment_id}", None, payment_id
            )
        except PaymentError as exc:
            return PaymentResult(success=False, external_id=payment_id, error=exc.message)

        status = self._map_status(data.get("status"))
        return PaymentResult(
            success=True,
            external_id=str(data.get("id")),
            status=status,
            method=self._map_method(data.get("payment_method_id")),
            amount=Decimal(str(data.get("transaction_amount", 0))),
            raw=data,
        )

    async def refund_payment(
        self, payment_id: str, *, amount: Decimal | None = None
    ) -> PaymentResult:
        """Estorna um pagamento, total ou parcialmente.

        Args:
            payment_id: ID do pagamento no provedor.
            amount: Valor a estornar; ``None`` estorna o total.
        """
        if not payment_id:
            return PaymentResult(success=False, error="payment_id não informado")

        payload = {"amount": float(amount)} if amount is not None else {}
        try:
            data = await payment_circuit.call(
                self._request,
                "POST",
                f"/v1/payments/{payment_id}/refunds",
                payload,
                f"refund-{payment_id}",
            )
        except PaymentError as exc:
            logger.error("Falha ao estornar pagamento", payment_id=payment_id, error=exc.message)
            return PaymentResult(success=False, external_id=payment_id, error=exc.message)

        logger.info("Pagamento estornado", payment_id=payment_id, amount=str(amount or "total"))
        return PaymentResult(
            success=True,
            external_id=payment_id,
            status=PaymentStatus.REFUNDED,
            amount=Decimal(str(data.get("amount", amount or 0))),
            raw=data,
        )

    # ------------------------------------------------------------- webhook
    async def process_webhook(self, payload: dict[str, Any]) -> PaymentResult | None:
        """Interpreta a notificação do provedor e consulta o status real.

        O corpo do webhook não é fonte de verdade: ele apenas indica *qual*
        pagamento mudou. O status é sempre reconsultado na API.

        Returns:
            :class:`PaymentResult` atualizado, ou ``None`` se o evento não é de
            pagamento.
        """
        topic = payload.get("type") or payload.get("topic")
        if topic not in {"payment", "payments"}:
            logger.debug("Webhook de pagamento ignorado", topic=topic)
            return None

        data = payload.get("data") or {}
        payment_id = str(data.get("id") or payload.get("data.id") or "")
        if not payment_id:
            logger.warning("Webhook de pagamento sem ID")
            return None

        result = await self.check_payment_status(payment_id)
        logger.info(
            "Webhook de pagamento processado",
            payment_id=payment_id,
            status=result.status.value,
        )
        return result

    # ---------------------------------------------------------- auxiliares
    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Executa uma chamada à API do MercadoPago.

        Raises:
            PaymentError: Erro de rede ou resposta com status >= 400.
        """
        if not settings.mercadopago_access_token:
            raise PaymentError("MERCADOPAGO_ACCESS_TOKEN não configurado")

        url = settings.mercadopago_api_url.rstrip("/") + path
        headers = {
            "Authorization": f"Bearer {settings.mercadopago_access_token}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["X-Idempotency-Key"] = f"{idempotency_key}-{uuid.uuid4().hex[:8]}"

        try:
            response = await self.client.request(method, url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise PaymentError("Timeout na API de pagamentos") from exc
        except httpx.HTTPError as exc:
            raise PaymentError(f"Erro de rede na API de pagamentos: {exc}") from exc

        if response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                body = {"message": response.text[:300]}
            message = body.get("message") or body.get("error") or "erro desconhecido"
            logger.error(
                "API de pagamentos retornou erro",
                status=response.status_code,
                path=path,
                message=message,
            )
            raise PaymentError(
                f"Pagamento recusado pelo provedor: {message}",
                status_code=response.status_code,
                payload={"cause": body.get("cause")},
            )

        try:
            return response.json()
        except ValueError as exc:
            raise PaymentError("Resposta inválida da API de pagamentos") from exc

    @staticmethod
    def _validate_amount(amount: Decimal) -> None:
        """Garante que o valor cobrado é positivo e acima do mínimo do provedor."""
        if amount is None or Decimal(str(amount)) <= 0:
            raise ValidationError("Valor do pagamento deve ser maior que zero")
        if Decimal(str(amount)) < Decimal("1.00"):
            raise ValidationError("Valor mínimo para pagamento online é R$ 1,00")

    @staticmethod
    def _build_payer(email: str | None, name: str | None, cpf: str | None) -> dict[str, Any]:
        """Monta o bloco ``payer`` exigido pelo provedor."""
        payer: dict[str, Any] = {
            "email": email if email and validate_email(email) else _PLACEHOLDER_EMAIL
        }
        if name:
            parts = name.strip().split()
            payer["first_name"] = parts[0]
            if len(parts) > 1:
                payer["last_name"] = " ".join(parts[1:])
        normalized_cpf = normalize_cpf(cpf)
        if normalized_cpf:
            payer["identification"] = {"type": "CPF", "number": normalized_cpf}
        return payer

    @staticmethod
    def _notification_url() -> str:
        """URL pública que recebe as notificações do provedor."""
        base = settings.cors_origins[0] if settings.cors_origins else "http://localhost:8000"
        return f"{base.rstrip('/')}{settings.api_v1_prefix}/webhook/payment"

    @staticmethod
    def _map_status(raw_status: Any) -> PaymentStatus:
        """Traduz o status do provedor para o enum interno."""
        return MERCADOPAGO_STATUS_MAP.get(str(raw_status or "").lower(), PaymentStatus.PENDING)

    @staticmethod
    def _map_method(raw_method: Any) -> PaymentMethod | None:
        """Traduz o método do provedor para o enum interno."""
        method = str(raw_method or "").lower()
        if method == "pix":
            return PaymentMethod.PIX
        if method.startswith("bol"):
            return PaymentMethod.BOLETO
        if method in {"debit_card", "debvisa", "debmaster"}:
            return PaymentMethod.DEBIT_CARD
        return PaymentMethod.CREDIT_CARD if method else None

    @staticmethod
    def _describe_rejection(status_detail: Any) -> str:
        """Traduz o motivo da recusa para uma orientação acionável."""
        reasons = {
            "cc_rejected_insufficient_amount": "Saldo ou limite insuficiente no cartão.",
            "cc_rejected_bad_filled_card_number": "Número do cartão incorreto.",
            "cc_rejected_bad_filled_date": "Data de validade incorreta.",
            "cc_rejected_bad_filled_security_code": "Código de segurança incorreto.",
            "cc_rejected_high_risk": "Pagamento recusado por segurança. Tente outro meio.",
            "cc_rejected_call_for_authorize": "Autorize a compra com o seu banco e tente novamente.",
            "cc_rejected_card_disabled": "Cartão desabilitado. Fale com o seu banco.",
            "cc_rejected_duplicated_payment": "Pagamento duplicado — já registramos essa cobrança.",
            "cc_rejected_max_attempts": "Muitas tentativas. Tente outro meio de pagamento.",
        }
        return reasons.get(
            str(status_detail or ""), "Pagamento não aprovado. Vamos tentar outra forma?"
        )

    @staticmethod
    def format_pix_message(result: PaymentResult, order_number: str) -> str:
        """Monta a mensagem de WhatsApp com o Pix copia-e-cola."""
        from app.utils.formatters import format_currency

        if not result.success or not result.qr_code:
            return "Não consegui gerar o Pix agora. 😕 " "Quer tentar outra forma de pagamento?"

        minutes = settings.payment_pix_expiration_minutes
        return (
            f"✅ Pedido {order_number} registrado!\n"
            f"Valor: *{format_currency(result.amount)}*\n\n"
            f"Copie o código Pix abaixo e pague no app do seu banco "
            f"(válido por {minutes} minutos):\n\n"
            f"```{result.qr_code}```\n\n"
            f"Assim que o pagamento cair, te aviso por aqui! 😊"
        )

    @staticmethod
    def format_boleto_message(result: PaymentResult, order_number: str) -> str:
        """Monta a mensagem de WhatsApp com os dados do boleto."""
        from app.utils.formatters import format_currency

        if not result.success:
            return "Não consegui gerar o boleto agora. Quer pagar com Pix?"

        lines = [
            f"✅ Pedido {order_number} registrado!",
            f"Valor: *{format_currency(result.amount)}*",
            "",
        ]
        if result.payment_url:
            lines.append(f"Boleto: {result.payment_url}")
        if result.barcode:
            lines.append(f"\nCódigo de barras:\n```{result.barcode}```")
        lines.append(
            f"\nVence em {settings.payment_boleto_expiration_days} dias. "
            "A compensação leva até 3 dias úteis."
        )
        return "\n".join(lines)
