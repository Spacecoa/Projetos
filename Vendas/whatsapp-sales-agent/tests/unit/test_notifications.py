"""Testes do serviço de notificações ativas."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.services.notification_service import NotificationService
from app.utils.constants import OrderStatus, PaymentStatus

pytestmark = pytest.mark.unit


@pytest.fixture
def service(db_session, fake_whatsapp) -> NotificationService:
    """Serviço de notificações com o WhatsApp substituído."""
    return NotificationService(db_session, whatsapp_service=fake_whatsapp)


class TestFollowUp:
    """Follow-up de carrinho abandonado."""

    async def test_envia_para_rascunho(self, service, fake_whatsapp, order) -> None:
        assert await service.send_follow_up(order.id) is True
        assert "carrinho" in fake_whatsapp.last_message.lower()
        assert "Camiseta Básica Algodão" in fake_whatsapp.last_message

    async def test_usa_o_primeiro_nome(self, service, fake_whatsapp, order) -> None:
        await service.send_follow_up(order.id)
        assert "Maria" in fake_whatsapp.last_message

    async def test_nao_envia_para_pedido_confirmado(
        self, db_session, service, fake_whatsapp, order
    ) -> None:
        order.status = OrderStatus.PAID
        await db_session.flush()

        assert await service.send_follow_up(order.id) is False
        assert fake_whatsapp.sent == []

    async def test_respeita_opt_out(
        self, db_session, service, fake_whatsapp, order, customer
    ) -> None:
        """LGPD: cliente que pediu para não receber não recebe."""
        customer.opted_out = True
        await db_session.flush()

        assert await service.send_follow_up(order.id) is False
        assert fake_whatsapp.sent == []

    async def test_nao_envia_para_cliente_bloqueado(
        self, db_session, service, order, customer
    ) -> None:
        customer.is_blocked = True
        await db_session.flush()

        assert await service.send_follow_up(order.id) is False

    async def test_pedido_inexistente(self, service) -> None:
        import uuid

        assert await service.send_follow_up(uuid.uuid4()) is False

    async def test_pedido_sem_itens(self, db_session, service, order) -> None:
        order.items = []
        await db_session.flush()

        assert await service.send_follow_up(order.id) is False


class TestPaymentReminder:
    """Lembrete de pagamento pendente."""

    async def test_envia_com_o_pix(self, db_session, service, fake_whatsapp, order) -> None:
        order.status = OrderStatus.PENDING_PAYMENT
        order.payment_qr_code = "00020126580014BR.GOV.BCB.PIX"
        order.payment_expires_at = datetime.now(UTC) + timedelta(minutes=20)
        await db_session.flush()

        assert await service.send_payment_reminder(order.id) is True
        assert "00020126580014BR.GOV.BCB.PIX" in fake_whatsapp.last_message
        assert "19 minutos" in fake_whatsapp.last_message

    async def test_avisa_quando_o_prazo_venceu(
        self, db_session, service, fake_whatsapp, order
    ) -> None:
        order.status = OrderStatus.PENDING_PAYMENT
        order.payment_expires_at = datetime.now(UTC) - timedelta(minutes=5)
        await db_session.flush()

        await service.send_payment_reminder(order.id)

        assert "prazo expirou" in fake_whatsapp.last_message

    async def test_usa_a_url_quando_nao_ha_pix(
        self, db_session, service, fake_whatsapp, order
    ) -> None:
        order.status = OrderStatus.PENDING_PAYMENT
        order.payment_url = "https://pagamento.example.com/abc"
        await db_session.flush()

        await service.send_payment_reminder(order.id)

        assert "https://pagamento.example.com/abc" in fake_whatsapp.last_message

    async def test_nao_lembra_pedido_ja_pago(
        self, db_session, service, fake_whatsapp, order
    ) -> None:
        order.payment_status = PaymentStatus.APPROVED
        await db_session.flush()

        assert await service.send_payment_reminder(order.id) is False
        assert fake_whatsapp.sent == []

    async def test_nao_lembra_rascunho(self, service, order) -> None:
        assert await service.send_payment_reminder(order.id) is False


class TestShippingNotifications:
    """Avisos de despacho, entrega e pagamento confirmado."""

    async def test_aviso_de_envio_com_rastreio(
        self, db_session, service, fake_whatsapp, order
    ) -> None:
        order.tracking_code = "BR123456789BR"
        order.tracking_url = "https://rastreio.example.com/BR123456789BR"
        order.estimated_delivery_date = datetime.now(UTC) + timedelta(days=5)
        await db_session.flush()

        assert await service.send_shipping_update(order.id) is True
        assert "BR123456789BR" in fake_whatsapp.last_message
        assert "Previsão de chegada" in fake_whatsapp.last_message

    async def test_aviso_de_envio_sem_rastreio(self, service, fake_whatsapp, order) -> None:
        assert await service.send_shipping_update(order.id) is True
        assert "saiu para entrega" in fake_whatsapp.last_message

    async def test_pedido_de_avaliacao_apos_entrega(
        self, db_session, service, fake_whatsapp, order
    ) -> None:
        order.status = OrderStatus.DELIVERED
        await db_session.flush()

        assert await service.send_delivery_confirmation(order.id) is True
        assert "de 1 a 5" in fake_whatsapp.last_message

    async def test_avaliacao_so_apos_entrega(self, service, order) -> None:
        assert await service.send_delivery_confirmation(order.id) is False

    async def test_confirmacao_de_pagamento(
        self, db_session, service, fake_whatsapp, order
    ) -> None:
        order.payment_status = PaymentStatus.APPROVED
        await db_session.flush()

        assert await service.send_payment_confirmed(order.id) is True
        assert "Pagamento confirmado" in fake_whatsapp.last_message
        assert "R$ 159,80" in fake_whatsapp.last_message


class TestTeamNotifications:
    """Notificações para a equipe da loja."""

    async def test_handoff(self, service, fake_whatsapp, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "admin_notification_whatsapp", "5511988887777")

        enviado = await service.notify_team_handoff(
            {
                "store_name": "Loja Teste",
                "customer_phone": "(11) 99999-8888",
                "reason": "Reclamação detectada",
                "priority": "urgent",
                "state": "cart_review",
                "cart_total": 159.8,
            }
        )

        assert enviado is True
        assert "Novo atendimento na fila" in fake_whatsapp.last_message

    async def test_handoff_sem_destino_configurado(
        self, service, fake_whatsapp, monkeypatch
    ) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "admin_notification_whatsapp", "")

        assert await service.notify_team_handoff({}) is False
        assert fake_whatsapp.sent == []

    async def test_novo_pedido(self, service, fake_whatsapp, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "admin_notification_whatsapp", "5511988887777")

        enviado = await service.notify_team_new_order(
            {
                "store_name": "Loja Teste",
                "order_number": "#000001",
                "customer_name": "Maria",
                "items": 2,
                "total": 159.8,
            }
        )

        assert enviado is True
        assert "Novo pedido" in fake_whatsapp.last_message
        assert "R$ 159,80" in fake_whatsapp.last_message

    async def test_relatorio_diario(self, service, fake_whatsapp, store) -> None:
        resumo = await service.send_daily_report(store.id)

        assert "today" in resumo
        assert "Resumo do dia" in fake_whatsapp.last_message
        assert store.name in fake_whatsapp.last_message

    async def test_relatorio_de_loja_inexistente(self, service) -> None:
        import uuid

        assert await service.send_daily_report(uuid.uuid4()) == {}


class TestMaintenance:
    """Rotinas de manutenção."""

    async def test_encontra_conversas_abandonadas(
        self, db_session, service, conversation_with_cart
    ) -> None:
        conversation_with_cart.last_message_at = datetime.now(UTC) - timedelta(hours=30)
        await db_session.flush()

        abandonadas = await service.find_abandoned_conversations()

        assert conversation_with_cart.id in {item.id for item in abandonadas}

    async def test_ignora_conversa_sem_carrinho(self, db_session, service, conversation) -> None:
        conversation.last_message_at = datetime.now(UTC) - timedelta(hours=30)
        await db_session.flush()

        abandonadas = await service.find_abandoned_conversations()

        assert conversation.id not in {item.id for item in abandonadas}

    async def test_sincronizacao_de_estoque(self, service, store, product) -> None:
        resultado = await service.sync_inventory(
            store.id,
            [
                {"sku": "CAM-001", "quantity": 42},
                {"sku": "NAO-EXISTE", "quantity": 7},
                {"sku": "", "quantity": 1},
            ],
        )

        assert resultado == {"updated": 1, "missing": 1}
        assert product.stock_quantity == 42
