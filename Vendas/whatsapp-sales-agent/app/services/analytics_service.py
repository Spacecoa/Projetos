"""Serviço de analytics: eventos, funil, vendas, performance e segmentação RFM."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import logger
from app.models.analytics import AnalyticsEvent
from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.message import Message
from app.models.order import Order
from app.utils.constants import (
    FUNNEL_STEPS,
    ConversationState,
    EventType,
    MessageDirection,
    OrderStatus,
)


class AnalyticsService:
    """Registro de eventos e agregações para o painel administrativo."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # --------------------------------------------------------------- track
    async def track_event(
        self,
        *,
        store_id: uuid.UUID,
        event_type: EventType,
        conversation_id: uuid.UUID | None = None,
        customer_id: uuid.UUID | None = None,
        order_id: uuid.UUID | None = None,
        product_id: uuid.UUID | None = None,
        value: Decimal | float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AnalyticsEvent:
        """Registra um evento analítico.

        Nunca levanta exceção por falha de gravação: perder uma métrica é
        aceitável, interromper um atendimento não é.
        """
        event = AnalyticsEvent(
            store_id=store_id,
            event_type=event_type,
            conversation_id=conversation_id,
            customer_id=customer_id,
            order_id=order_id,
            product_id=product_id,
            value=Decimal(str(value)) if value is not None else None,
            event_metadata=metadata or {},
        )
        try:
            self.session.add(event)
            await self.session.flush()
        except Exception as exc:  # noqa: BLE001 - métrica nunca quebra o fluxo
            logger.warning(
                "Falha ao registrar evento analítico",
                event_type=event_type.value,
                error=str(exc),
            )
        return event

    # ---------------------------------------------------------------- funil
    async def get_conversation_funnel(
        self,
        store_id: uuid.UUID,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> dict[str, Any]:
        """Calcula o funil de conversão por etapa.

        Cada etapa é contada por *conversas distintas* que a atingiram — contar
        eventos inflaria as etapas iniciais, onde há muitas mensagens por
        conversa.

        Returns:
            Dicionário com as etapas, suas contagens e taxas de conversão.
        """
        start, end = self._resolve_period(start, end)

        result = await self.session.execute(
            select(
                AnalyticsEvent.event_type,
                func.count(func.distinct(AnalyticsEvent.conversation_id)),
            )
            .where(
                AnalyticsEvent.store_id == store_id,
                AnalyticsEvent.created_at.between(start, end),
                AnalyticsEvent.event_type.in_(list(FUNNEL_STEPS)),
            )
            .group_by(AnalyticsEvent.event_type)
        )
        counts = dict(result.all())

        top = counts.get(FUNNEL_STEPS[0], 0)
        steps: list[dict[str, Any]] = []
        previous = top

        for event_type in FUNNEL_STEPS:
            count = counts.get(event_type, 0)
            steps.append(
                {
                    "step": event_type.value,
                    "count": count,
                    "conversion_from_previous": (round(count / previous, 4) if previous else 0.0),
                    "conversion_from_top": round(count / top, 4) if top else 0.0,
                    "drop_off": max(0, previous - count),
                }
            )
            previous = count or previous

        orders = counts.get(EventType.ORDER_PLACED, 0)
        return {
            "period": {"start": start.isoformat(), "end": end.isoformat()},
            "steps": steps,
            "total_conversations": top,
            "total_orders": orders,
            "overall_conversion_rate": round(orders / top, 4) if top else 0.0,
        }

    # --------------------------------------------------------------- vendas
    async def get_sales_report(
        self,
        store_id: uuid.UUID,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> dict[str, Any]:
        """Relatório de vendas: receita, ticket médio e produtos mais vendidos."""
        start, end = self._resolve_period(start, end)

        paid_statuses = [
            OrderStatus.PAID,
            OrderStatus.PROCESSING,
            OrderStatus.SHIPPED,
            OrderStatus.DELIVERED,
        ]

        totals = (
            await self.session.execute(
                select(
                    func.count(Order.id),
                    func.coalesce(func.sum(Order.total), 0),
                    func.coalesce(func.avg(Order.total), 0),
                ).where(
                    Order.store_id == store_id,
                    Order.created_at.between(start, end),
                    Order.status.in_(paid_statuses),
                )
            )
        ).one()

        order_count, revenue, average_ticket = totals

        by_status_rows = (
            await self.session.execute(
                select(Order.status, func.count(Order.id), func.coalesce(func.sum(Order.total), 0))
                .where(Order.store_id == store_id, Order.created_at.between(start, end))
                .group_by(Order.status)
            )
        ).all()

        by_payment_rows = (
            await self.session.execute(
                select(Order.payment_method, func.count(Order.id))
                .where(
                    Order.store_id == store_id,
                    Order.created_at.between(start, end),
                    Order.status.in_(paid_statuses),
                )
                .group_by(Order.payment_method)
            )
        ).all()

        return {
            "period": {"start": start.isoformat(), "end": end.isoformat()},
            "orders": int(order_count),
            "revenue": float(revenue),
            "average_ticket": float(average_ticket),
            "by_status": {
                status.value: {"count": count, "total": float(total)}
                for status, count, total in by_status_rows
            },
            "by_payment_method": {
                (method.value if method else "não definido"): count
                for method, count in by_payment_rows
            },
            "top_products": await self.get_top_products(store_id, start=start, end=end),
        }

    async def get_top_products(
        self,
        store_id: uuid.UUID,
        *,
        start: datetime,
        end: datetime,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Produtos mais vendidos no período, a partir dos eventos de pedido.

        Os itens vivem em JSONB; agregá-los em SQL exigiria funções específicas
        do PostgreSQL. Como o volume por período de relatório é pequeno, a
        agregação é feita em Python e o resultado é cacheável pelo chamador.
        """
        result = await self.session.execute(
            select(Order.items).where(
                Order.store_id == store_id,
                Order.created_at.between(start, end),
                Order.status.in_(
                    [
                        OrderStatus.PAID,
                        OrderStatus.PROCESSING,
                        OrderStatus.SHIPPED,
                        OrderStatus.DELIVERED,
                    ]
                ),
            )
        )

        tally: dict[str, dict[str, Any]] = {}
        for (items,) in result.all():
            for item in items or []:
                key = str(item.get("product_id") or item.get("sku") or item.get("name"))
                entry = tally.setdefault(
                    key,
                    {
                        "product_id": item.get("product_id"),
                        "name": item.get("name"),
                        "sku": item.get("sku"),
                        "quantity": 0,
                        "revenue": 0.0,
                    },
                )
                entry["quantity"] += int(item.get("quantity", 0))
                entry["revenue"] += float(item.get("total", 0))

        ranked = sorted(tally.values(), key=lambda entry: entry["revenue"], reverse=True)
        return ranked[:limit]

    # ---------------------------------------------------------- performance
    async def get_agent_performance(
        self,
        store_id: uuid.UUID,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> dict[str, Any]:
        """Métricas de performance do agente: latência, resolução e satisfação."""
        start, end = self._resolve_period(start, end)

        latency = (
            await self.session.execute(
                select(
                    func.coalesce(func.avg(Message.llm_response_time_ms), 0),
                    func.coalesce(func.max(Message.llm_response_time_ms), 0),
                    func.count(Message.id),
                ).where(
                    Message.store_id == store_id,
                    Message.created_at.between(start, end),
                    Message.direction == MessageDirection.OUTBOUND,
                    Message.llm_response_time_ms.isnot(None),
                )
            )
        ).one()

        avg_response_ms, max_response_ms, responses = latency

        conversation_stats = (
            await self.session.execute(
                select(
                    func.count(Conversation.id),
                    func.sum(
                        case(
                            (
                                Conversation.current_state == ConversationState.HUMAN_HANDOFF,
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    func.coalesce(func.avg(Conversation.satisfaction_score), 0),
                    func.coalesce(func.avg(Conversation.message_count), 0),
                ).where(
                    Conversation.store_id == store_id,
                    Conversation.created_at.between(start, end),
                )
            )
        ).one()

        total_conversations, handoffs, satisfaction, avg_messages = conversation_stats
        handoffs = int(handoffs or 0)
        total_conversations = int(total_conversations or 0)

        converted = (
            await self.session.execute(
                select(func.count(func.distinct(Order.conversation_id))).where(
                    Order.store_id == store_id,
                    Order.created_at.between(start, end),
                    Order.status.notin_([OrderStatus.DRAFT, OrderStatus.CANCELLED]),
                )
            )
        ).scalar_one()

        errors = (
            await self.session.execute(
                select(func.count(AnalyticsEvent.id)).where(
                    AnalyticsEvent.store_id == store_id,
                    AnalyticsEvent.created_at.between(start, end),
                    AnalyticsEvent.event_type == EventType.ERROR,
                )
            )
        ).scalar_one()

        return {
            "period": {"start": start.isoformat(), "end": end.isoformat()},
            "avg_response_time_ms": int(avg_response_ms or 0),
            "max_response_time_ms": int(max_response_ms or 0),
            "llm_responses": int(responses or 0),
            "total_conversations": total_conversations,
            "handoffs": handoffs,
            "handoff_rate": (
                round(handoffs / total_conversations, 4) if total_conversations else 0.0
            ),
            "resolution_rate": (
                round((total_conversations - handoffs) / total_conversations, 4)
                if total_conversations
                else 0.0
            ),
            "conversion_rate": (
                round(int(converted) / total_conversations, 4) if total_conversations else 0.0
            ),
            "avg_satisfaction": round(float(satisfaction or 0), 2),
            "avg_messages_per_conversation": round(float(avg_messages or 0), 1),
            "errors": int(errors),
        }

    # ------------------------------------------------------------ segmentos
    async def get_customer_segments(
        self, store_id: uuid.UUID, *, reference: datetime | None = None
    ) -> dict[str, Any]:
        """Segmentação RFM (recência, frequência, valor) da base de clientes.

        Os cortes são fixos e pensados para varejo de WhatsApp — mais estáveis
        entre lojas do que quintis calculados sobre bases pequenas.
        """
        now = reference or datetime.now(UTC)

        result = await self.session.execute(
            select(
                Customer.id,
                Customer.name,
                Customer.phone,
                Customer.total_orders,
                Customer.total_spent,
                Customer.last_contact_at,
            ).where(Customer.store_id == store_id, Customer.is_blocked.is_(False))
        )

        segments: dict[str, list[dict[str, Any]]] = {
            "champions": [],
            "loyal": [],
            "potential": [],
            "at_risk": [],
            "lost": [],
            "new": [],
        }

        for customer_id, name, phone, orders, spent, last_contact in result.all():
            days_since = (now - self._as_utc(last_contact)).days
            spent_value = float(spent or 0)
            orders = int(orders or 0)

            recency = (
                5
                if days_since <= 7
                else (
                    4
                    if days_since <= 30
                    else 3 if days_since <= 90 else 2 if days_since <= 180 else 1
                )
            )
            frequency = (
                5
                if orders >= 10
                else 4 if orders >= 5 else 3 if orders >= 3 else 2 if orders >= 1 else 1
            )
            monetary = (
                5
                if spent_value >= 2000
                else (
                    4
                    if spent_value >= 1000
                    else 3 if spent_value >= 500 else 2 if spent_value > 0 else 1
                )
            )

            entry = {
                "customer_id": str(customer_id),
                "name": name,
                "phone": phone,
                "orders": orders,
                "total_spent": spent_value,
                "days_since_contact": days_since,
                "rfm": f"{recency}{frequency}{monetary}",
            }

            if orders == 0:
                segment = "new" if days_since <= 30 else "lost"
            elif recency >= 4 and frequency >= 4:
                segment = "champions"
            elif frequency >= 3:
                segment = "loyal" if recency >= 3 else "at_risk"
            elif recency >= 4:
                segment = "potential"
            elif recency <= 2:
                segment = "lost"
            else:
                segment = "at_risk"

            segments[segment].append(entry)

        return {
            "reference_date": now.isoformat(),
            "segments": {
                name: {
                    "count": len(entries),
                    "total_value": round(sum(entry["total_spent"] for entry in entries), 2),
                    "customers": sorted(
                        entries, key=lambda entry: entry["total_spent"], reverse=True
                    )[:20],
                }
                for name, entries in segments.items()
            },
            "total_customers": sum(len(entries) for entries in segments.values()),
        }

    # ------------------------------------------------------------- resumo
    async def get_dashboard_summary(self, store_id: uuid.UUID) -> dict[str, Any]:
        """Indicadores da visão inicial do painel (hoje vs. ontem)."""
        now = datetime.now(UTC)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        yesterday_start = today_start - timedelta(days=1)

        today = await self._period_snapshot(store_id, today_start, now)
        yesterday = await self._period_snapshot(store_id, yesterday_start, today_start)

        pending_handoffs = (
            await self.session.execute(
                select(func.count(Conversation.id)).where(
                    Conversation.store_id == store_id,
                    Conversation.current_state == ConversationState.HUMAN_HANDOFF,
                    Conversation.assigned_human_id.is_(None),
                )
            )
        ).scalar_one()

        return {
            "today": today,
            "yesterday": yesterday,
            "trends": {
                key: self._trend(today[key], yesterday[key])
                for key in ("conversations", "orders", "revenue")
            },
            "pending_handoffs": int(pending_handoffs),
        }

    async def _period_snapshot(
        self, store_id: uuid.UUID, start: datetime, end: datetime
    ) -> dict[str, Any]:
        """Contagens básicas de um período."""
        conversations = (
            await self.session.execute(
                select(func.count(Conversation.id)).where(
                    Conversation.store_id == store_id,
                    Conversation.created_at.between(start, end),
                )
            )
        ).scalar_one()

        orders, revenue = (
            await self.session.execute(
                select(func.count(Order.id), func.coalesce(func.sum(Order.total), 0)).where(
                    Order.store_id == store_id,
                    Order.created_at.between(start, end),
                    Order.status.notin_([OrderStatus.DRAFT, OrderStatus.CANCELLED]),
                )
            )
        ).one()

        messages = (
            await self.session.execute(
                select(func.count(Message.id)).where(
                    Message.store_id == store_id, Message.created_at.between(start, end)
                )
            )
        ).scalar_one()

        return {
            "conversations": int(conversations),
            "orders": int(orders),
            "revenue": float(revenue),
            "messages": int(messages),
        }

    # ---------------------------------------------------------- auxiliares
    @staticmethod
    def _trend(current: float, previous: float) -> float:
        """Variação percentual entre dois períodos."""
        if not previous:
            return 1.0 if current else 0.0
        return round((current - previous) / previous, 4)

    @staticmethod
    def _resolve_period(start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
        """Normaliza o período, usando os últimos 30 dias por padrão."""
        resolved_end = end or datetime.now(UTC)
        resolved_start = start or (resolved_end - timedelta(days=30))
        if resolved_start.tzinfo is None:
            resolved_start = resolved_start.replace(tzinfo=UTC)
        if resolved_end.tzinfo is None:
            resolved_end = resolved_end.replace(tzinfo=UTC)
        return resolved_start, resolved_end

    @staticmethod
    def _as_utc(value: datetime | None) -> datetime:
        """Converte para UTC tratando valores ausentes."""
        if value is None:
            return datetime.now(UTC)
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
