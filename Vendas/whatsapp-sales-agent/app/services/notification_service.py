"""Notificações ativas: follow-up, lembretes, avisos de envio e relatórios.

Este módulo concentra a *lógica* das notificações; o agendamento e a execução
assíncrona ficam em :mod:`app.tasks.celery_tasks`. A separação permite testar
as regras sem depender de um broker.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.logging import logger
from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.order import Order
from app.models.store import Store
from app.services.analytics_service import AnalyticsService
from app.services.shipping_service import ShippingService
from app.services.whatsapp_service import WhatsAppService
from app.utils.constants import ConversationStatus, EventType, OrderStatus, PaymentStatus
from app.utils.formatters import format_currency, format_date, format_order_items
from app.utils.helpers import ensure_utc


class NotificationService:
    """Monta e dispara as mensagens ativas para clientes e equipe."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        whatsapp_service: WhatsAppService | None = None,
        shipping_service: ShippingService | None = None,
    ) -> None:
        self.session = session
        self.whatsapp = whatsapp_service or WhatsAppService()
        self.shipping = shipping_service or ShippingService()
        self.analytics = AnalyticsService(session)

    # ------------------------------------------------------- carrinho
    async def send_follow_up(self, order_id: uuid.UUID) -> bool:
        """Envia o follow-up de carrinho abandonado.

        Só dispara se o pedido continuar em rascunho e o cliente não tiver
        optado por não receber mensagens ativas (LGPD).

        Returns:
            ``True`` se a mensagem foi enviada.
        """
        order = await self.session.get(Order, order_id)
        if order is None or order.status is not OrderStatus.DRAFT:
            return False

        customer = await self.session.get(Customer, order.customer_id)
        store = await self.session.get(Store, order.store_id)
        if customer is None or store is None:
            return False
        if customer.opted_out or customer.is_blocked:
            logger.info("Follow-up suprimido por opt-out", customer_id=str(customer.id))
            return False

        items = order.item_list
        if not items:
            return False

        first_item = items[0].get("name", "seu item")
        message = (
            f"Oi{', ' + customer.display_name if customer.name else ''}! 😊\n"
            f"Vi que você deixou *{first_item}* no carrinho. "
            f"Ainda quer garantir? Posso finalizar pra você agora!"
        )

        result = await self.whatsapp.send_text(customer.phone, message)
        if result.success:
            logger.info(
                "Follow-up de carrinho enviado",
                order=order.formatted_number,
                customer_id=str(customer.id),
            )
            await self.analytics.track_event(
                store_id=store.id,
                event_type=EventType.MESSAGE_SENT,
                customer_id=customer.id,
                order_id=order.id,
                metadata={"type": "cart_follow_up"},
            )
        return result.success

    # ------------------------------------------------------- pagamento
    async def send_payment_reminder(self, order_id: uuid.UUID) -> bool:
        """Lembra o cliente de um Pix ou boleto ainda não pago."""
        order = await self.session.get(Order, order_id)
        if order is None or order.payment_status is PaymentStatus.APPROVED:
            return False
        if order.status not in {OrderStatus.PENDING_PAYMENT, OrderStatus.RESERVED}:
            return False

        customer = await self.session.get(Customer, order.customer_id)
        if customer is None or customer.opted_out:
            return False

        lines = [
            f"Oi! Seu pedido {order.formatted_number} está reservado, "
            f"mas o pagamento ainda não caiu. 😊",
            f"Total: *{format_currency(order.total)}*",
        ]

        if order.payment_expires_at:
            # Drivers que não preservam o offset devolvem datetime ingênuo;
            # subtrair de um datetime com timezone levantaria TypeError.
            remaining = ensure_utc(order.payment_expires_at) - datetime.now(UTC)
            minutes = max(0, int(remaining.total_seconds() // 60))
            if minutes <= 0:
                lines.append("\nO prazo expirou, mas posso gerar um novo agora. Quer?")
            else:
                lines.append(f"\n⏰ Válido por mais {minutes} minutos.")

        if order.payment_qr_code:
            lines.append(f"\nCódigo Pix:\n```{order.payment_qr_code}```")
        elif order.payment_url:
            lines.append(f"\nPagar: {order.payment_url}")

        result = await self.whatsapp.send_text(customer.phone, "\n".join(lines))
        if result.success:
            logger.info("Lembrete de pagamento enviado", order=order.formatted_number)
        return result.success

    # ----------------------------------------------------------- envio
    async def send_shipping_update(
        self, order_id: uuid.UUID, *, tracking_code: str | None = None
    ) -> bool:
        """Avisa o cliente de que o pedido foi despachado, com o rastreio."""
        order = await self.session.get(Order, order_id)
        if order is None:
            return False

        customer = await self.session.get(Customer, order.customer_id)
        if customer is None:
            return False

        code = tracking_code or order.tracking_code
        lines = [
            f"📦 Boas notícias! Seu pedido {order.formatted_number} saiu para entrega!",
        ]
        if code:
            lines.append(f"\nCódigo de rastreio: `{code}`")
            if order.tracking_url:
                lines.append(f"Acompanhe: {order.tracking_url}")
        if order.estimated_delivery_date:
            lines.append(f"Previsão de chegada: *{format_date(order.estimated_delivery_date)}*")
        lines.append("\nQualquer dúvida é só chamar! 😊")

        result = await self.whatsapp.send_text(customer.phone, "\n".join(lines))
        if result.success:
            logger.info("Aviso de envio entregue", order=order.formatted_number, tracking=code)
        return result.success

    async def send_delivery_confirmation(self, order_id: uuid.UUID) -> bool:
        """Pede avaliação alguns dias após a entrega."""
        order = await self.session.get(Order, order_id)
        if order is None or order.status is not OrderStatus.DELIVERED:
            return False

        customer = await self.session.get(Customer, order.customer_id)
        store = await self.session.get(Store, order.store_id)
        if customer is None or store is None or customer.opted_out:
            return False

        message = (
            f"Oi{', ' + customer.display_name if customer.name else ''}! "
            f"Seu pedido {order.formatted_number} foi entregue há alguns dias. 😊\n\n"
            f"Como foi sua experiência com a {store.name}? "
            f"Responda de 1 a 5 — sua opinião nos ajuda muito!"
        )
        result = await self.whatsapp.send_text(customer.phone, message)
        return result.success

    async def send_payment_confirmed(self, order_id: uuid.UUID) -> bool:
        """Confirma ao cliente que o pagamento foi aprovado."""
        order = await self.session.get(Order, order_id)
        if order is None:
            return False

        customer = await self.session.get(Customer, order.customer_id)
        if customer is None:
            return False

        lines = [
            "✅ *Pagamento confirmado!*",
            f"Pedido {order.formatted_number} — {format_currency(order.total)}",
            "",
            format_order_items(order.item_list),
            "",
            "Já estamos preparando tudo. Te aviso quando despachar! 📦",
        ]
        result = await self.whatsapp.send_text(customer.phone, "\n".join(lines))
        if result.success:
            logger.info("Confirmação de pagamento enviada", order=order.formatted_number)
        return result.success

    # ----------------------------------------------------------- equipe
    async def notify_team_handoff(self, payload: dict[str, Any]) -> bool:
        """Avisa a equipe sobre um novo atendimento na fila."""
        from app.services.human_handoff_service import HumanHandoffService

        destination = settings.admin_notification_whatsapp
        if not destination:
            logger.debug("ADMIN_NOTIFICATION_WHATSAPP não configurado")
            return False

        message = HumanHandoffService.build_team_notification(payload)
        result = await self.whatsapp.send_text(destination, message)
        return result.success

    async def notify_team_new_order(self, payload: dict[str, Any]) -> bool:
        """Avisa a equipe sobre um novo pedido fechado."""
        destination = settings.admin_notification_whatsapp
        if not destination:
            return False

        message = (
            f"🛒 *Novo pedido!*\n\n"
            f"Loja: {payload.get('store_name')}\n"
            f"Pedido: {payload.get('order_number')}\n"
            f"Cliente: {payload.get('customer_name')}\n"
            f"Itens: {payload.get('items')}\n"
            f"Total: {format_currency(payload.get('total', 0))}"
        )
        result = await self.whatsapp.send_text(destination, message)
        return result.success

    async def send_daily_report(self, store_id: uuid.UUID) -> dict[str, Any]:
        """Monta e envia o resumo diário para a equipe da loja.

        Returns:
            O resumo calculado (útil para inspeção e testes).
        """
        store = await self.session.get(Store, store_id)
        if store is None:
            return {}

        summary = await self.analytics.get_dashboard_summary(store_id)
        today = summary["today"]
        trends = summary["trends"]

        def arrow(value: float) -> str:
            return "📈" if value > 0 else "📉" if value < 0 else "➡️"

        message = (
            f"📊 *Resumo do dia — {store.name}*\n"
            f"{format_date(datetime.now(UTC))}\n\n"
            f"Conversas: *{today['conversations']}* "
            f"{arrow(trends['conversations'])} {trends['conversations']:+.0%}\n"
            f"Pedidos: *{today['orders']}* "
            f"{arrow(trends['orders'])} {trends['orders']:+.0%}\n"
            f"Receita: *{format_currency(today['revenue'])}* "
            f"{arrow(trends['revenue'])} {trends['revenue']:+.0%}\n"
            f"Mensagens: {today['messages']}\n"
            f"Atendimentos na fila: {summary['pending_handoffs']}"
        )

        destination = store.whatsapp_number or settings.admin_notification_whatsapp
        if destination:
            await self.whatsapp.send_text(destination, message)

        logger.info("Relatório diário enviado", store_id=str(store_id))
        return summary

    # ------------------------------------------------------- manutenção
    async def find_abandoned_conversations(self, *, hours: int | None = None) -> list[Conversation]:
        """Conversas ativas com carrinho e sem interação há N horas."""
        threshold = datetime.now(UTC) - timedelta(hours=hours or settings.cart_abandonment_hours)
        result = await self.session.execute(
            select(Conversation).where(
                Conversation.status == ConversationStatus.ACTIVE,
                Conversation.last_message_at < threshold,
                Conversation.last_message_at > threshold - timedelta(days=3),
            )
        )
        return [
            conversation
            for conversation in result.scalars().all()
            if not conversation.cart_is_empty
        ]

    async def sync_inventory(
        self, store_id: uuid.UUID, items: list[dict[str, Any]]
    ) -> dict[str, int]:
        """Sincroniza o estoque a partir de um payload do ERP.

        Args:
            store_id: Loja a atualizar.
            items: Lista de ``{"sku": str, "quantity": int}``.

        Returns:
            Contagem de itens atualizados e não encontrados.
        """
        from app.services.catalog_service import CatalogService

        catalog = CatalogService(self.session)
        updated = 0
        missing = 0

        for item in items:
            sku = str(item.get("sku") or "").strip()
            if not sku:
                continue
            quantity = int(item.get("quantity", 0))
            product = await catalog.update_stock(store_id, sku, quantity)
            if product is None:
                missing += 1
            else:
                updated += 1

        logger.info(
            "Sincronização de estoque concluída",
            store_id=str(store_id),
            updated=updated,
            missing=missing,
        )
        return {"updated": updated, "missing": missing}
