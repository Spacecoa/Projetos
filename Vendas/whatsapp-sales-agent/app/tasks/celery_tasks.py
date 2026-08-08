"""Tasks assíncronas do Celery.

Como o Celery é síncrono e todo o domínio é assíncrono, cada task roda seu
corpo em um event loop dedicado através de :func:`run_async`.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, TypeVar

from celery import Task
from sqlalchemy import func, select

from app.config import settings
from app.core.logging import logger
from app.database import session_scope
from app.models.analytics import AnalyticsEvent, DailyMetric
from app.models.conversation import Conversation
from app.models.order import Order
from app.models.store import Store
from app.services.analytics_service import AnalyticsService
from app.services.catalog_service import CatalogService
from app.services.notification_service import NotificationService
from app.tasks.celery_app import celery_app
from app.utils.constants import (
    ConversationState,
    ConversationStatus,
    EventType,
    HandoffReason,
    MessageDirection,
    OrderStatus,
    PaymentStatus,
)

T = TypeVar("T")


def run_async(coro: Awaitable[T]) -> T:
    """Executa uma corrotina em um event loop próprio da task.

    Um loop novo por task evita que conexões assíncronas (asyncpg, httpx)
    vazem entre execuções do worker.
    """
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)
    finally:
        try:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        finally:
            loop.close()
            asyncio.set_event_loop(None)


class BaseTask(Task):
    """Task base com retry exponencial para falhas transitórias."""

    autoretry_for = (Exception,)
    retry_backoff = True
    retry_backoff_max = 600
    retry_jitter = True
    max_retries = 3

    def on_failure(
        self, exc: Exception, task_id: str, args: Any, kwargs: Any, einfo: Any
    ) -> None:  # pragma: no cover - callback do Celery
        logger.error(
            "Task falhou definitivamente",
            task=self.name,
            task_id=task_id,
            error=str(exc),
        )


# ---------------------------------------------------------------------------
# Processamento de mensagens
# ---------------------------------------------------------------------------


@celery_app.task(
    base=BaseTask, bind=True, name="app.tasks.celery_tasks.process_inbound_message_task"
)
def process_inbound_message_task(
    self: Task, store_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """Processa uma mensagem recebida fora do ciclo do webhook.

    Usado quando o webhook precisa responder imediatamente (evita timeout do
    provedor) e o processamento é longo.
    """

    async def _run() -> dict[str, Any]:
        from app.services.conversation_service import ConversationService
        from app.services.whatsapp_service import WhatsAppService

        inbound = WhatsAppService.parse_inbound_webhook(payload)
        if inbound is None:
            return {"skipped": "not_a_message"}

        async with session_scope() as session:
            store = await session.get(Store, uuid.UUID(store_id))
            if store is None:
                return {"skipped": "store_not_found"}

            service = ConversationService(session)
            try:
                result = await service.process_inbound_message(store, inbound)
                return result.to_dict()
            finally:
                await service.whatsapp.aclose()
                await service.shipping.aclose()

    return run_async(_run())


# ---------------------------------------------------------------------------
# Notificações ao cliente
# ---------------------------------------------------------------------------


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.send_follow_up_task")
def send_follow_up_task(order_id: str) -> bool:
    """Envia o follow-up de carrinho abandonado (24h por padrão)."""

    async def _run() -> bool:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                return await service.send_follow_up(uuid.UUID(order_id))
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.send_payment_reminder_task")
def send_payment_reminder_task(order_id: str) -> bool:
    """Lembra o cliente de um pagamento pendente (15 min por padrão)."""

    async def _run() -> bool:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                return await service.send_payment_reminder(uuid.UUID(order_id))
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.send_shipping_update_task")
def send_shipping_update_task(order_id: str, tracking_code: str | None = None) -> bool:
    """Avisa o cliente de que o pedido foi despachado."""

    async def _run() -> bool:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                return await service.send_shipping_update(
                    uuid.UUID(order_id), tracking_code=tracking_code
                )
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.send_delivery_confirmation_task")
def send_delivery_confirmation_task(order_id: str) -> bool:
    """Pede avaliação alguns dias após a entrega."""

    async def _run() -> bool:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                return await service.send_delivery_confirmation(uuid.UUID(order_id))
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.send_payment_confirmed_task")
def send_payment_confirmed_task(order_id: str) -> bool:
    """Confirma ao cliente que o pagamento foi aprovado."""

    async def _run() -> bool:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                return await service.send_payment_confirmed(uuid.UUID(order_id))
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


# ---------------------------------------------------------------------------
# Notificações à equipe
# ---------------------------------------------------------------------------


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.notify_handoff_task")
def notify_handoff_task(payload: dict[str, Any]) -> bool:
    """Avisa a equipe sobre um novo atendimento na fila."""

    async def _run() -> bool:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                return await service.notify_team_handoff(payload)
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.notify_new_order_task")
def notify_new_order_task(payload: dict[str, Any]) -> bool:
    """Avisa a equipe sobre um novo pedido."""

    async def _run() -> bool:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                return await service.notify_team_new_order(payload)
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.send_daily_report_task")
def send_daily_report_task(store_id: str | None = None) -> dict[str, Any]:
    """Envia o relatório diário para uma loja ou para todas as ativas."""

    async def _run() -> dict[str, Any]:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                if store_id:
                    return {store_id: await service.send_daily_report(uuid.UUID(store_id))}

                result = await session.execute(select(Store.id).where(Store.is_active.is_(True)))
                reports: dict[str, Any] = {}
                for row in result.scalars().all():
                    reports[str(row)] = await service.send_daily_report(row)
                return reports
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


# ---------------------------------------------------------------------------
# Rotinas periódicas
# ---------------------------------------------------------------------------


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.release_expired_reservations_task")
def release_expired_reservations_task() -> int:
    """Libera as reservas de estoque vencidas."""

    async def _run() -> int:
        async with session_scope() as session:
            return await CatalogService(session).release_expired_reservations()

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.check_abandoned_carts_task")
def check_abandoned_carts_task() -> int:
    """Agenda o follow-up dos carrinhos abandonados.

    Returns:
        Quantidade de follow-ups agendados.
    """

    async def _run() -> int:
        from app.services.order_service import OrderService

        async with session_scope() as session:
            orders = await OrderService(session).find_abandoned_carts()
            for order in orders:
                metadata = dict(order.order_metadata or {})
                if metadata.get("follow_up_sent"):
                    continue
                send_follow_up_task.delay(str(order.id))
                metadata["follow_up_sent"] = datetime.now(UTC).isoformat()
                order.order_metadata = metadata
            return len(orders)

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.check_pending_payments_task")
def check_pending_payments_task() -> dict[str, int]:
    """Reconcilia pagamentos pendentes com o provedor.

    O webhook pode se perder; esta rotina é a rede de segurança que garante que
    um pedido pago não fique preso em "aguardando pagamento".
    """

    async def _run() -> dict[str, int]:
        from app.services.order_service import OrderService
        from app.services.payment_service import PaymentService

        approved = 0
        expired = 0

        async with session_scope() as session:
            result = await session.execute(
                select(Order).where(
                    Order.status == OrderStatus.PENDING_PAYMENT,
                    Order.payment_status.in_([PaymentStatus.PENDING, PaymentStatus.IN_PROCESS]),
                    Order.payment_external_id.isnot(None),
                    Order.created_at > datetime.now(UTC) - timedelta(days=5),
                )
            )
            orders = list(result.scalars().all())
            order_service = OrderService(session)

            async with PaymentService() as payments:
                for order in orders:
                    status = await payments.check_payment_status(order.payment_external_id or "")
                    if not status.success:
                        continue

                    if status.status is PaymentStatus.APPROVED:
                        await order_service.mark_as_paid(order)
                        send_payment_confirmed_task.delay(str(order.id))
                        approved += 1
                    elif (
                        status.status
                        in {
                            PaymentStatus.CANCELLED,
                            PaymentStatus.REJECTED,
                        }
                        or order.payment_expired
                    ):
                        await order_service.cancel_order(
                            order, reason="Pagamento não confirmado no prazo"
                        )
                        expired += 1

        logger.info("Reconciliação de pagamentos", approved=approved, expired=expired)
        return {"approved": approved, "expired": expired}

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.check_state_timeouts_task")
def check_state_timeouts_task() -> int:
    """Escala conversas paradas no mesmo estado além do tempo limite."""

    async def _run() -> int:
        from app.services.human_handoff_service import HumanHandoffService

        threshold = datetime.now(UTC) - timedelta(minutes=settings.state_timeout_minutes)
        escalated = 0

        async with session_scope() as session:
            result = await session.execute(
                select(Conversation).where(
                    Conversation.status == ConversationStatus.ACTIVE,
                    Conversation.state_entered_at < threshold,
                    Conversation.current_state.in_(
                        [
                            ConversationState.CHECKOUT,
                            ConversationState.CART_REVIEW,
                            ConversationState.PAYMENT_PENDING,
                            ConversationState.ANSWERING_QUESTIONS,
                        ]
                    ),
                )
            )
            handoff = HumanHandoffService(session)
            for conversation in result.scalars().all():
                # Carrinho vazio parado não merece um atendente; só encerra.
                if conversation.cart_is_empty:
                    conversation.status = ConversationStatus.CLOSED
                    conversation.closed_at = datetime.now(UTC)
                    continue
                await handoff.request_handoff(conversation, reason=HandoffReason.STATE_TIMEOUT)
                escalated += 1

        logger.info("Timeouts de estado processados", escalated=escalated)
        return escalated

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.update_shipping_tracking_task")
def update_shipping_tracking_task() -> dict[str, int]:
    """Atualiza o rastreio dos pedidos em trânsito e avisa entregas."""

    async def _run() -> dict[str, int]:
        from app.services.shipping_service import ShippingService

        checked = 0
        delivered = 0

        async with session_scope() as session:
            result = await session.execute(
                select(Order).where(
                    Order.status == OrderStatus.SHIPPED,
                    Order.tracking_code.isnot(None),
                    Order.shipped_at > datetime.now(UTC) - timedelta(days=45),
                )
            )
            orders = list(result.scalars().all())

            shipping = ShippingService()
            try:
                for order in orders:
                    checked += 1
                    info = await shipping.get_tracking_info(order.tracking_code or "")
                    if info.delivered and order.delivered_at is None:
                        order.status = OrderStatus.DELIVERED
                        order.delivered_at = datetime.now(UTC)
                        delivered += 1
            finally:
                await shipping.aclose()

        logger.info("Rastreios atualizados", checked=checked, delivered=delivered)
        return {"checked": checked, "delivered": delivered}

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.request_delivery_reviews_task")
def request_delivery_reviews_task() -> int:
    """Solicita avaliação dos pedidos entregues há N dias."""

    async def _run() -> int:
        target_start = datetime.now(UTC) - timedelta(days=settings.review_request_days + 1)
        target_end = datetime.now(UTC) - timedelta(days=settings.review_request_days)

        async with session_scope() as session:
            result = await session.execute(
                select(Order).where(
                    Order.status == OrderStatus.DELIVERED,
                    Order.delivered_at.between(target_start, target_end),
                )
            )
            orders = list(result.scalars().all())
            for order in orders:
                metadata = dict(order.order_metadata or {})
                if metadata.get("review_requested"):
                    continue
                send_delivery_confirmation_task.delay(str(order.id))
                metadata["review_requested"] = datetime.now(UTC).isoformat()
                order.order_metadata = metadata
            return len(orders)

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.aggregate_daily_metrics_task")
def aggregate_daily_metrics_task(target_date: str | None = None) -> int:
    """Consolida as métricas do dia anterior em ``daily_metrics``.

    Returns:
        Número de lojas processadas.
    """

    async def _run() -> int:
        from app.models.message import Message

        day = (
            date.fromisoformat(target_date)
            if target_date
            else (datetime.now(UTC) - timedelta(days=1)).date()
        )
        start = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
        end = start + timedelta(days=1)
        processed = 0

        async with session_scope() as session:
            stores = (
                (await session.execute(select(Store.id).where(Store.is_active.is_(True))))
                .scalars()
                .all()
            )

            for store_id in stores:
                conversations = (
                    await session.execute(
                        select(func.count(Conversation.id)).where(
                            Conversation.store_id == store_id,
                            Conversation.created_at.between(start, end),
                        )
                    )
                ).scalar_one()

                message_rows = (
                    await session.execute(
                        select(Message.direction, func.count(Message.id))
                        .where(
                            Message.store_id == store_id,
                            Message.created_at.between(start, end),
                        )
                        .group_by(Message.direction)
                    )
                ).all()
                messages_by_direction = {direction: int(count) for direction, count in message_rows}
                inbound_count = messages_by_direction.get(MessageDirection.INBOUND, 0)
                outbound_count = messages_by_direction.get(MessageDirection.OUTBOUND, 0)

                orders_placed, revenue = (
                    await session.execute(
                        select(
                            func.count(Order.id),
                            func.coalesce(func.sum(Order.total), 0),
                        ).where(
                            Order.store_id == store_id,
                            Order.created_at.between(start, end),
                            Order.status.notin_([OrderStatus.DRAFT, OrderStatus.CANCELLED]),
                        )
                    )
                ).one()

                orders_paid = (
                    await session.execute(
                        select(func.count(Order.id)).where(
                            Order.store_id == store_id,
                            Order.paid_at.between(start, end),
                        )
                    )
                ).scalar_one()

                handoffs = (
                    await session.execute(
                        select(func.count(AnalyticsEvent.id)).where(
                            AnalyticsEvent.store_id == store_id,
                            AnalyticsEvent.created_at.between(start, end),
                            AnalyticsEvent.event_type == EventType.HUMAN_HANDOFF,
                        )
                    )
                ).scalar_one()

                errors = (
                    await session.execute(
                        select(func.count(AnalyticsEvent.id)).where(
                            AnalyticsEvent.store_id == store_id,
                            AnalyticsEvent.created_at.between(start, end),
                            AnalyticsEvent.event_type == EventType.ERROR,
                        )
                    )
                ).scalar_one()

                avg_latency = (
                    await session.execute(
                        select(func.coalesce(func.avg(Message.llm_response_time_ms), 0)).where(
                            Message.store_id == store_id,
                            Message.created_at.between(start, end),
                        )
                    )
                ).scalar_one()

                existing = (
                    await session.execute(
                        select(DailyMetric).where(
                            DailyMetric.store_id == store_id,
                            DailyMetric.metric_date == day,
                        )
                    )
                ).scalar_one_or_none()

                metric = existing or DailyMetric(store_id=store_id, metric_date=day)
                metric.conversations_started = int(conversations)
                metric.messages_received = inbound_count
                metric.messages_sent = outbound_count
                metric.orders_placed = int(orders_placed)
                metric.orders_paid = int(orders_paid)
                metric.revenue = Decimal(str(revenue))
                metric.handoffs = int(handoffs)
                metric.errors = int(errors)
                metric.avg_response_time_ms = int(avg_latency or 0)

                if existing is None:
                    session.add(metric)
                processed += 1

        logger.info("Métricas diárias consolidadas", date=day.isoformat(), stores=processed)
        return processed

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.sync_inventory_task")
def sync_inventory_task(store_id: str, items: list[dict[str, Any]]) -> dict[str, int]:
    """Sincroniza o estoque a partir de um payload do ERP."""

    async def _run() -> dict[str, int]:
        async with session_scope() as session:
            service = NotificationService(session)
            try:
                return await service.sync_inventory(uuid.UUID(store_id), items)
            finally:
                await service.whatsapp.aclose()

    return run_async(_run())


@celery_app.task(base=BaseTask, name="app.tasks.celery_tasks.track_event_task")
def track_event_task(payload: dict[str, Any]) -> bool:
    """Registra um evento analítico fora do caminho crítico da requisição."""

    async def _run() -> bool:
        async with session_scope() as session:
            await AnalyticsService(session).track_event(
                store_id=uuid.UUID(payload["store_id"]),
                event_type=EventType(payload["event_type"]),
                conversation_id=(
                    uuid.UUID(payload["conversation_id"])
                    if payload.get("conversation_id")
                    else None
                ),
                customer_id=(
                    uuid.UUID(payload["customer_id"]) if payload.get("customer_id") else None
                ),
                order_id=uuid.UUID(payload["order_id"]) if payload.get("order_id") else None,
                product_id=(
                    uuid.UUID(payload["product_id"]) if payload.get("product_id") else None
                ),
                value=payload.get("value"),
                metadata=payload.get("metadata"),
            )
            return True

    return run_async(_run())
