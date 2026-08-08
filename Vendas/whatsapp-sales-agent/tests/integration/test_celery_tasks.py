"""Testes de integração das tasks do Celery.

As tasks são funções síncronas que abrem seu próprio event loop, então estes
testes também são síncronos. O ``session_scope`` é substituído por um que
aponta para um SQLite em arquivo — assim cada loop criado pela task consegue
abrir sua própria conexão para o mesmo banco.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Conversation, Customer, Order, Product, Store
from app.models.conversation import empty_context
from app.services.whatsapp_service import SendResult, WhatsAppService
from app.tasks import celery_tasks
from app.utils.constants import (
    ConversationState,
    ConversationStatus,
    MessageDirection,
    OrderStatus,
    PaymentStatus,
    StockStatus,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def task_db(tmp_path) -> str:
    """Banco SQLite em arquivo com o schema criado."""
    url = f"sqlite+aiosqlite:///{tmp_path}/tasks.db"

    async def _setup() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_setup())
    return url


@pytest.fixture
def run_in_task_db(task_db):
    """Executa uma corrotina contra o banco das tasks, em um loop próprio."""

    def _run(coro_factory) -> Any:
        async def _inner() -> Any:
            engine = create_async_engine(task_db)
            try:
                factory = async_sessionmaker(bind=engine, expire_on_commit=False)
                async with factory() as session:
                    try:
                        result = await coro_factory(session)
                        await session.commit()
                        return result
                    finally:
                        await session.close()
            finally:
                # Sem o dispose a conexão fica presa no loop já encerrado e a
                # próxima task não enxerga o que foi gravado aqui.
                await engine.dispose()

        return asyncio.run(_inner())

    return _run


@pytest.fixture(autouse=True)
def patched_environment(task_db, monkeypatch):
    """Substitui o ``session_scope`` e silencia os efeitos externos."""

    @asynccontextmanager
    async def scope():
        engine = create_async_engine(task_db)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        try:
            async with factory() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise
                finally:
                    await session.close()
        finally:
            await engine.dispose()

    monkeypatch.setattr(celery_tasks, "session_scope", scope)

    enviados: list[dict[str, str]] = []

    async def fake_send(self, phone: str, text: str, **_kwargs: Any) -> SendResult:
        enviados.append({"phone": phone, "text": text})
        return SendResult(success=True, message_id=f"msg-{len(enviados)}")

    monkeypatch.setattr(WhatsAppService, "send_text", fake_send)

    # As tasks encadeiam outras via .delay; registra em vez de publicar no broker.
    agendadas: list[tuple[str, tuple[Any, ...]]] = []
    for name in (
        "send_follow_up_task",
        "send_payment_reminder_task",
        "send_shipping_update_task",
        "send_delivery_confirmation_task",
        "send_payment_confirmed_task",
    ):
        task = getattr(celery_tasks, name)
        monkeypatch.setattr(
            task,
            "delay",
            lambda *args, _name=name, **_kwargs: agendadas.append((_name, args)),
        )

    return {"enviados": enviados, "agendadas": agendadas}


# ---------------------------------------------------------------------------
# Fábricas de dados
# ---------------------------------------------------------------------------


async def criar_loja(session) -> Store:
    store = Store(name="Loja Task", slug=f"loja-task-{uuid.uuid4().hex[:6]}")
    session.add(store)
    await session.flush()
    return store


async def criar_produto(session, store_id, *, reserved: int = 0) -> Product:
    product = Product(
        store_id=store_id,
        sku=f"SKU-{uuid.uuid4().hex[:6].upper()}",
        name="Produto de Task",
        category="testes",
        base_price=Decimal("100.00"),
        sale_price=Decimal("80.00"),
        stock_quantity=20,
        reserved_quantity=reserved,
        stock_status=StockStatus.IN_STOCK,
    )
    session.add(product)
    await session.flush()
    return product


async def criar_cliente(session, store_id) -> Customer:
    customer = Customer(store_id=store_id, phone="5511999998888", name="Cliente Task")
    session.add(customer)
    await session.flush()
    return customer


async def criar_pedido(session, store, customer, product, **overrides: Any) -> Order:
    order = Order(
        store_id=store.id,
        customer_id=customer.id,
        order_number=1,
        status=OrderStatus.DRAFT,
        items=[
            {
                "product_id": str(product.id),
                "name": product.name,
                "sku": product.sku,
                "quantity": 1,
                "unit_price": 80.0,
                "total": 80.0,
                "attributes": {},
            }
        ],
    )
    order.recalculate_totals()
    for field, value in overrides.items():
        setattr(order, field, value)
    session.add(order)
    await session.flush()
    return order


# ---------------------------------------------------------------------------
# Testes
# ---------------------------------------------------------------------------


class TestStockReservationTask:
    """Liberação de reservas vencidas."""

    def test_libera_reserva_expirada(self, run_in_task_db) -> None:
        from app.models.handoff import StockReservation

        async def seed(session):
            store = await criar_loja(session)
            product = await criar_produto(session, store.id, reserved=5)
            session.add(
                StockReservation(
                    store_id=store.id,
                    product_id=product.id,
                    quantity=5,
                    expires_at=datetime.now(UTC) - timedelta(minutes=10),
                )
            )
            await session.flush()
            return product.id

        product_id = run_in_task_db(seed)

        assert celery_tasks.release_expired_reservations_task() == 1

        async def check(session):
            return (await session.get(Product, product_id)).reserved_quantity

        assert run_in_task_db(check) == 0

    def test_mantem_reserva_vigente(self, run_in_task_db) -> None:
        from app.models.handoff import StockReservation

        async def seed(session):
            store = await criar_loja(session)
            product = await criar_produto(session, store.id, reserved=3)
            session.add(
                StockReservation(
                    store_id=store.id,
                    product_id=product.id,
                    quantity=3,
                    expires_at=datetime.now(UTC) + timedelta(minutes=20),
                )
            )
            await session.flush()

        run_in_task_db(seed)

        assert celery_tasks.release_expired_reservations_task() == 0


class TestAbandonedCartTask:
    """Detecção de carrinhos abandonados."""

    def test_agenda_follow_up(self, run_in_task_db, patched_environment) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            order = await criar_pedido(session, store, customer, product)
            order.updated_at = datetime.now(UTC) - timedelta(hours=30)
            await session.flush()
            return order.id

        order_id = run_in_task_db(seed)

        assert celery_tasks.check_abandoned_carts_task() == 1
        assert patched_environment["agendadas"][0][0] == "send_follow_up_task"

        # A segunda execução não reenvia. São duas proteções somadas: a marca
        # 'follow_up_sent' no pedido e o próprio toque em updated_at, que tira o
        # pedido da janela de abandono.
        assert celery_tasks.check_abandoned_carts_task() == 0
        assert len(patched_environment["agendadas"]) == 1

        async def check(session):
            return (await session.get(Order, order_id)).order_metadata

        assert "follow_up_sent" in run_in_task_db(check)

    def test_ignora_pedido_recente(self, run_in_task_db) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            await criar_pedido(session, store, customer, product)

        run_in_task_db(seed)

        assert celery_tasks.check_abandoned_carts_task() == 0


class TestNotificationTasks:
    """Tasks que falam com o cliente."""

    def test_follow_up(self, run_in_task_db, patched_environment) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            order = await criar_pedido(session, store, customer, product)
            return str(order.id)

        order_id = run_in_task_db(seed)

        assert celery_tasks.send_follow_up_task(order_id) is True
        assert "carrinho" in patched_environment["enviados"][0]["text"].lower()

    def test_lembrete_de_pagamento(self, run_in_task_db, patched_environment) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            order = await criar_pedido(
                session,
                store,
                customer,
                product,
                status=OrderStatus.PENDING_PAYMENT,
                payment_qr_code="00020126PIX",
                payment_expires_at=datetime.now(UTC) + timedelta(minutes=20),
            )
            return str(order.id)

        order_id = run_in_task_db(seed)

        assert celery_tasks.send_payment_reminder_task(order_id) is True
        assert "00020126PIX" in patched_environment["enviados"][0]["text"]

    def test_aviso_de_envio(self, run_in_task_db, patched_environment) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            order = await criar_pedido(
                session, store, customer, product, status=OrderStatus.SHIPPED
            )
            return str(order.id)

        order_id = run_in_task_db(seed)

        assert celery_tasks.send_shipping_update_task(order_id, "BR123456789BR") is True
        assert "BR123456789BR" in patched_environment["enviados"][0]["text"]

    def test_confirmacao_de_pagamento(self, run_in_task_db, patched_environment) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            order = await criar_pedido(
                session,
                store,
                customer,
                product,
                status=OrderStatus.PAID,
                payment_status=PaymentStatus.APPROVED,
            )
            return str(order.id)

        order_id = run_in_task_db(seed)

        assert celery_tasks.send_payment_confirmed_task(order_id) is True
        assert "Pagamento confirmado" in patched_environment["enviados"][0]["text"]

    def test_pedido_de_avaliacao(self, run_in_task_db, patched_environment) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            order = await criar_pedido(
                session,
                store,
                customer,
                product,
                status=OrderStatus.DELIVERED,
                delivered_at=datetime.now(UTC),
            )
            return str(order.id)

        order_id = run_in_task_db(seed)

        assert celery_tasks.send_delivery_confirmation_task(order_id) is True

    def test_notificacoes_da_equipe(self, patched_environment, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "admin_notification_whatsapp", "5511988887777")

        assert (
            celery_tasks.notify_handoff_task(
                {
                    "store_name": "Loja",
                    "customer_phone": "(11) 99999-8888",
                    "reason": "Reclamação",
                    "priority": "urgent",
                    "state": "cart_review",
                    "cart_total": 100.0,
                }
            )
            is True
        )
        assert (
            celery_tasks.notify_new_order_task(
                {
                    "store_name": "Loja",
                    "order_number": "#000001",
                    "customer_name": "Maria",
                    "items": 1,
                    "total": 80.0,
                }
            )
            is True
        )
        assert len(patched_environment["enviados"]) == 2


class TestScheduledTasks:
    """Rotinas periódicas de manutenção."""

    def test_timeout_de_estado_escala(self, run_in_task_db) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            conversation = Conversation(
                store_id=store.id,
                customer_id=customer.id,
                phone=customer.phone,
                status=ConversationStatus.ACTIVE,
                current_state=ConversationState.CHECKOUT,
                context=empty_context(),
                state_entered_at=datetime.now(UTC) - timedelta(minutes=30),
            )
            conversation.set_cart(
                [
                    {
                        "product_id": str(product.id),
                        "name": product.name,
                        "quantity": 1,
                        "unit_price": 80.0,
                    }
                ]
            )
            session.add(conversation)
            await session.flush()
            return conversation.id

        conversation_id = run_in_task_db(seed)

        assert celery_tasks.check_state_timeouts_task() == 1

        async def check(session):
            return (await session.get(Conversation, conversation_id)).current_state

        assert run_in_task_db(check) is ConversationState.HUMAN_HANDOFF

    def test_timeout_sem_carrinho_encerra_a_conversa(self, run_in_task_db) -> None:
        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            conversation = Conversation(
                store_id=store.id,
                customer_id=customer.id,
                phone=customer.phone,
                status=ConversationStatus.ACTIVE,
                current_state=ConversationState.CART_REVIEW,
                context=empty_context(),
                state_entered_at=datetime.now(UTC) - timedelta(minutes=30),
            )
            session.add(conversation)
            await session.flush()
            return conversation.id

        conversation_id = run_in_task_db(seed)

        assert celery_tasks.check_state_timeouts_task() == 0

        async def check(session):
            return (await session.get(Conversation, conversation_id)).status

        assert run_in_task_db(check) is ConversationStatus.CLOSED

    def test_solicita_avaliacoes(self, run_in_task_db, patched_environment) -> None:
        from app.config import settings

        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            await criar_pedido(
                session,
                store,
                customer,
                product,
                status=OrderStatus.DELIVERED,
                delivered_at=datetime.now(UTC)
                - timedelta(days=settings.review_request_days, hours=12),
            )

        run_in_task_db(seed)

        assert celery_tasks.request_delivery_reviews_task() == 1
        assert patched_environment["agendadas"][0][0] == "send_delivery_confirmation_task"

    def test_atualiza_rastreios(self, run_in_task_db, monkeypatch) -> None:
        from app.services.shipping_service import ShippingService, TrackingInfo

        async def fake_tracking(self, code: str) -> TrackingInfo:
            return TrackingInfo(code=code, status="Entregue", delivered=True)

        monkeypatch.setattr(ShippingService, "get_tracking_info", fake_tracking)

        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)
            order = await criar_pedido(
                session,
                store,
                customer,
                product,
                status=OrderStatus.SHIPPED,
                tracking_code="BR123456789BR",
                shipped_at=datetime.now(UTC) - timedelta(days=3),
            )
            return order.id

        order_id = run_in_task_db(seed)

        resultado = celery_tasks.update_shipping_tracking_task()

        assert resultado == {"checked": 1, "delivered": 1}

        async def check(session):
            return (await session.get(Order, order_id)).status

        assert run_in_task_db(check) is OrderStatus.DELIVERED

    def test_consolida_metricas_diarias(self, run_in_task_db) -> None:
        from sqlalchemy import select

        from app.models.analytics import DailyMetric
        from app.models.message import Message

        ontem = (datetime.now(UTC) - timedelta(days=1)).date()
        instante = datetime.combine(ontem, datetime.min.time(), tzinfo=UTC) + timedelta(hours=10)

        async def seed(session):
            store = await criar_loja(session)
            customer = await criar_cliente(session, store.id)
            product = await criar_produto(session, store.id)

            conversation = Conversation(
                store_id=store.id,
                customer_id=customer.id,
                phone=customer.phone,
                context=empty_context(),
                created_at=instante,
            )
            session.add(conversation)
            await session.flush()

            session.add_all(
                [
                    Message(
                        conversation_id=conversation.id,
                        store_id=store.id,
                        direction=MessageDirection.INBOUND,
                        content="oi",
                        created_at=instante,
                        llm_response_time_ms=0,
                    ),
                    Message(
                        conversation_id=conversation.id,
                        store_id=store.id,
                        direction=MessageDirection.OUTBOUND,
                        content="olá!",
                        created_at=instante,
                        llm_response_time_ms=900,
                    ),
                ]
            )
            order = await criar_pedido(
                session,
                store,
                customer,
                product,
                status=OrderStatus.PAID,
                paid_at=instante,
            )
            order.created_at = instante
            await session.flush()
            return store.id

        store_id = run_in_task_db(seed)

        assert celery_tasks.aggregate_daily_metrics_task(ontem.isoformat()) == 1

        async def check(session):
            return (
                await session.execute(select(DailyMetric).where(DailyMetric.store_id == store_id))
            ).scalar_one()

        metric = run_in_task_db(check)
        assert metric.conversations_started == 1
        assert metric.messages_received == 1
        assert metric.messages_sent == 1
        assert metric.orders_placed == 1
        assert metric.orders_paid == 1
        assert float(metric.revenue) == pytest.approx(80.0)

        # Reexecutar atualiza o mesmo registro em vez de duplicar.
        assert celery_tasks.aggregate_daily_metrics_task(ontem.isoformat()) == 1

    def test_relatorio_diario_de_todas_as_lojas(
        self, run_in_task_db, patched_environment, monkeypatch
    ) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "admin_notification_whatsapp", "5511988887777")

        async def seed(session):
            await criar_loja(session)
            await criar_loja(session)

        run_in_task_db(seed)

        relatorios = celery_tasks.send_daily_report_task()

        assert len(relatorios) == 2
        assert len(patched_environment["enviados"]) == 2

    def test_sincronizacao_de_estoque(self, run_in_task_db) -> None:
        async def seed(session):
            store = await criar_loja(session)
            product = await criar_produto(session, store.id)
            return str(store.id), product.sku

        store_id, sku = run_in_task_db(seed)

        resultado = celery_tasks.sync_inventory_task(
            store_id, [{"sku": sku, "quantity": 99}, {"sku": "INEXISTENTE", "quantity": 1}]
        )

        assert resultado == {"updated": 1, "missing": 1}

    def test_registro_de_evento_analitico(self, run_in_task_db) -> None:
        from sqlalchemy import select

        from app.models.analytics import AnalyticsEvent

        async def seed(session):
            store = await criar_loja(session)
            return str(store.id)

        store_id = run_in_task_db(seed)

        assert (
            celery_tasks.track_event_task(
                {
                    "store_id": store_id,
                    "event_type": "order_placed",
                    "value": 80.0,
                    "metadata": {"origem": "teste"},
                }
            )
            is True
        )

        async def check(session):
            return (await session.execute(select(AnalyticsEvent))).scalars().all()

        eventos = run_in_task_db(check)
        assert len(eventos) == 1


class TestProcessInboundTask:
    """Processamento assíncrono de mensagem recebida."""

    def test_payload_que_nao_e_mensagem(self) -> None:
        resultado = celery_tasks.process_inbound_message_task(
            str(uuid.uuid4()), {"event": "connection.update", "data": {}}
        )

        assert resultado == {"skipped": "not_a_message"}

    def test_loja_inexistente(self) -> None:
        payload = {
            "event": "messages.upsert",
            "data": {
                "key": {
                    "remoteJid": "5511999998888@s.whatsapp.net",
                    "fromMe": False,
                    "id": "wamid-1",
                },
                "message": {"conversation": "oi"},
                "messageTimestamp": int(datetime.now(UTC).timestamp()),
            },
        }

        resultado = celery_tasks.process_inbound_message_task(str(uuid.uuid4()), payload)

        assert resultado == {"skipped": "store_not_found"}
