"""Webhooks: WhatsApp, pagamento e entrega.

Todos validam a assinatura antes de processar e respondem 200 mesmo em erro de
processamento — os provedores reenfileiram indefinidamente diante de erro, o
que transformaria uma falha pontual em tempestade de reentregas.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Header, Request, status
from sqlalchemy import select

from app.api.deps import (
    ConversationServiceDep,
    DBSession,
    RedisClient,
    enforce_phone_rate_limit,
    resolve_webhook_store,
)
from app.config import settings
from app.core.exceptions import RateLimitError, WebhookSignatureError
from app.core.logging import logger
from app.core.security import verify_hmac_signature, verify_mercadopago_signature
from app.models.order import Order
from app.schemas.conversation import WebhookResponse
from app.services.order_service import OrderService
from app.services.payment_service import PaymentService
from app.services.whatsapp_service import WhatsAppService
from app.utils.constants import OrderStatus, PaymentStatus

router = APIRouter(prefix="/webhook", tags=["webhooks"])


# ---------------------------------------------------------------------------
# WhatsApp
# ---------------------------------------------------------------------------


@router.post(
    "/whatsapp",
    response_model=WebhookResponse,
    status_code=status.HTTP_200_OK,
    summary="Recebe mensagens do WhatsApp",
)
async def whatsapp_webhook(
    request: Request,
    session: DBSession,
    redis_client: RedisClient,
    conversation_service: ConversationServiceDep,
    x_webhook_signature: Annotated[str | None, Header(alias="X-Webhook-Signature")] = None,
    x_store_slug: Annotated[str | None, Header(alias="X-Store-Slug")] = None,
    x_store_id: Annotated[str | None, Header(alias="X-Store-ID")] = None,
) -> WebhookResponse:
    """Processa uma mensagem recebida do WhatsApp.

    O fluxo completo (NLP → LLM → ações → resposta) roda de forma síncrona
    porque o provedor espera apenas o 200 — a resposta ao cliente é enviada em
    outra conexão, pela API de envio.
    """
    body = await request.body()

    if settings.whatsapp_webhook_secret and not verify_hmac_signature(
        body, x_webhook_signature or "", settings.whatsapp_webhook_secret
    ):
        logger.warning("Webhook de WhatsApp com assinatura inválida")
        raise WebhookSignatureError("whatsapp")

    try:
        payload: dict[str, Any] = await request.json()
    except ValueError:
        return WebhookResponse(received=True, processed=False, detail="payload_inválido")

    inbound = WhatsAppService.parse_inbound_webhook(payload)
    if inbound is None:
        return WebhookResponse(received=True, processed=False, detail="evento_ignorado")
    if inbound.is_empty:
        return WebhookResponse(received=True, processed=False, detail="mensagem_vazia")

    try:
        await enforce_phone_rate_limit(redis_client, inbound.phone)
    except RateLimitError:
        logger.warning("Rate limit por telefone atingido", phone=inbound.phone)
        return WebhookResponse(received=True, processed=False, detail="rate_limit")

    store = await resolve_webhook_store(session, x_store_slug=x_store_slug, x_store_id=x_store_id)

    logger.info(
        "Mensagem recebida",
        store_id=str(store.id),
        phone=inbound.phone,
        type=inbound.message_type.value,
    )

    try:
        result = await conversation_service.process_inbound_message(store, inbound)
    except Exception as exc:  # noqa: BLE001 - o provedor não deve reenviar
        logger.exception("Falha ao processar mensagem do WhatsApp", phone=inbound.phone)
        return WebhookResponse(received=True, processed=False, detail=str(exc)[:200])

    return WebhookResponse(
        received=True,
        processed=result.skipped_reason is None,
        detail=result.skipped_reason or result.state.value if result.state else None,
    )


@router.get("/whatsapp", include_in_schema=False)
async def whatsapp_webhook_verification(request: Request) -> dict[str, Any]:
    """Responde ao desafio de verificação usado por alguns provedores."""
    challenge = request.query_params.get("hub.challenge")
    if challenge:
        return {"hub.challenge": challenge}
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Pagamento
# ---------------------------------------------------------------------------


@router.post(
    "/payment",
    response_model=WebhookResponse,
    status_code=status.HTTP_200_OK,
    summary="Recebe notificações de pagamento",
)
async def payment_webhook(
    request: Request,
    session: DBSession,
    background_tasks: BackgroundTasks,
    x_signature: Annotated[str | None, Header(alias="x-signature")] = None,
    x_request_id: Annotated[str | None, Header(alias="x-request-id")] = None,
) -> WebhookResponse:
    """Processa a notificação de mudança de status de um pagamento.

    O status nunca é lido do corpo: o serviço reconsulta a API do provedor,
    o que torna o endpoint imune a notificações forjadas.
    """
    try:
        payload: dict[str, Any] = await request.json()
    except ValueError:
        return WebhookResponse(received=True, processed=False, detail="payload_inválido")

    data_id = str((payload.get("data") or {}).get("id") or "")

    if settings.mercadopago_webhook_secret:
        valid = verify_mercadopago_signature(
            x_signature or "",
            x_request_id or "",
            data_id,
            settings.mercadopago_webhook_secret,
        )
        if not valid:
            logger.warning("Webhook de pagamento com assinatura inválida", data_id=data_id)
            raise WebhookSignatureError("mercadopago")

    async with PaymentService() as payments:
        result = await payments.process_webhook(payload)

    if result is None or not result.success:
        return WebhookResponse(received=True, processed=False, detail="evento_ignorado")

    external_reference = (result.raw or {}).get("external_reference")
    order = await _find_order(session, external_reference, result.external_id)
    if order is None:
        logger.warning(
            "Pagamento sem pedido correspondente",
            payment_id=result.external_id,
            reference=external_reference,
        )
        return WebhookResponse(received=True, processed=False, detail="pedido_não_encontrado")

    order_service = OrderService(session)

    if result.status is PaymentStatus.APPROVED:
        await order_service.mark_as_paid(order, payment_external_id=result.external_id)
        background_tasks.add_task(_notify_payment_confirmed, str(order.id))
        detail = "pagamento_aprovado"

    elif result.status in {PaymentStatus.REJECTED, PaymentStatus.CANCELLED}:
        order.payment_status = result.status
        if order.can_transition_to(OrderStatus.CANCELLED):
            await order_service.cancel_order(order, reason="Pagamento não aprovado")
        detail = "pagamento_recusado"

    elif result.status is PaymentStatus.REFUNDED:
        order.payment_status = PaymentStatus.REFUNDED
        if order.can_transition_to(OrderStatus.REFUNDED):
            await order_service.update_status(order, OrderStatus.REFUNDED)
        detail = "pagamento_estornado"

    else:
        order.payment_status = result.status
        detail = f"status_{result.status.value}"

    await session.flush()
    logger.info(
        "Webhook de pagamento processado",
        order=order.formatted_number,
        status=result.status.value,
    )
    return WebhookResponse(received=True, processed=True, detail=detail)


async def _find_order(
    session: Any, external_reference: str | None, payment_id: str | None
) -> Order | None:
    """Localiza o pedido pela referência externa ou pelo ID do pagamento."""
    if external_reference:
        try:
            order = await session.get(Order, uuid.UUID(str(external_reference)))
            if order is not None:
                return order
        except (ValueError, TypeError):
            pass

    if payment_id:
        result = await session.execute(
            select(Order).where(Order.payment_external_id == str(payment_id))
        )
        return result.scalar_one_or_none()
    return None


def _notify_payment_confirmed(order_id: str) -> None:
    """Enfileira o aviso de pagamento confirmado ao cliente."""
    try:
        from app.tasks.celery_tasks import send_payment_confirmed_task

        send_payment_confirmed_task.delay(order_id)
    except Exception as exc:  # noqa: BLE001 - broker indisponível
        logger.error("Falha ao enfileirar confirmação de pagamento", error=str(exc))


# ---------------------------------------------------------------------------
# Entrega
# ---------------------------------------------------------------------------


@router.post(
    "/shipping",
    response_model=WebhookResponse,
    status_code=status.HTTP_200_OK,
    summary="Recebe atualizações de entrega",
)
async def shipping_webhook(
    request: Request,
    session: DBSession,
    background_tasks: BackgroundTasks,
    x_webhook_signature: Annotated[str | None, Header(alias="X-Webhook-Signature")] = None,
) -> WebhookResponse:
    """Atualiza o status do pedido a partir do evento do transportador."""
    body = await request.body()

    if settings.whatsapp_webhook_secret and not verify_hmac_signature(
        body, x_webhook_signature or "", settings.whatsapp_webhook_secret
    ):
        raise WebhookSignatureError("shipping")

    try:
        payload: dict[str, Any] = await request.json()
    except ValueError:
        return WebhookResponse(received=True, processed=False, detail="payload_inválido")

    tracking_code = (
        str(
            payload.get("tracking_code")
            or payload.get("codigo")
            or (payload.get("data") or {}).get("tracking")
            or ""
        )
        .strip()
        .upper()
    )
    if not tracking_code:
        return WebhookResponse(received=True, processed=False, detail="sem_codigo_rastreio")

    result = await session.execute(select(Order).where(Order.tracking_code == tracking_code))
    order = result.scalar_one_or_none()
    if order is None:
        return WebhookResponse(received=True, processed=False, detail="pedido_não_encontrado")

    raw_status = str(payload.get("status") or payload.get("evento") or "").lower()
    order_service = OrderService(session)

    if any(marker in raw_status for marker in ("delivered", "entregue", "bde")):
        if order.can_transition_to(OrderStatus.DELIVERED):
            await order_service.update_status(order, OrderStatus.DELIVERED)
        detail = "entregue"
    elif any(marker in raw_status for marker in ("shipped", "postado", "transito", "trânsito")):
        if order.can_transition_to(OrderStatus.SHIPPED):
            await order_service.update_status(order, OrderStatus.SHIPPED)
            background_tasks.add_task(_notify_shipping, str(order.id), tracking_code)
        detail = "em_transito"
    else:
        detail = f"status_ignorado:{raw_status[:40]}"

    await session.flush()
    logger.info(
        "Webhook de entrega processado",
        order=order.formatted_number,
        tracking=tracking_code,
        detail=detail,
    )
    return WebhookResponse(received=True, processed=True, detail=detail)


def _notify_shipping(order_id: str, tracking_code: str) -> None:
    """Enfileira o aviso de despacho ao cliente."""
    try:
        from app.tasks.celery_tasks import send_shipping_update_task

        send_shipping_update_task.delay(order_id, tracking_code)
    except Exception as exc:  # noqa: BLE001 - broker indisponível
        logger.error("Falha ao enfileirar aviso de envio", error=str(exc))
