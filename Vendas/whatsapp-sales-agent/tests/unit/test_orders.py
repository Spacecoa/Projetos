"""Testes de cálculo, edição e ciclo de vida dos pedidos."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.core.exceptions import (
    BusinessRuleError,
    NotFoundError,
    OrderNotEditableError,
    OutOfStockError,
    ValidationError,
)
from app.services.order_service import OrderService
from app.utils.constants import OrderStatus, PaymentMethod, PaymentStatus

pytestmark = pytest.mark.unit


class TestOrderTotals:
    """Composição do valor do pedido."""

    async def test_subtotal_soma_os_itens(self, order) -> None:
        assert order.subtotal == Decimal("159.80")

    async def test_total_inclui_frete_e_desconto(self, order) -> None:
        order.shipping_cost = Decimal("20.00")
        order.discount = Decimal("15.00")

        total = order.recalculate_totals()

        assert total == Decimal("164.80")

    async def test_total_inclui_taxas(self, order) -> None:
        order.taxes = Decimal("5.50")
        assert order.recalculate_totals() == Decimal("165.30")

    async def test_total_nunca_fica_negativo(self, order) -> None:
        order.discount = Decimal("9999.00")
        assert order.recalculate_totals() == Decimal("0.00")

    async def test_total_de_linha_recalculado(self, order) -> None:
        order.recalculate_totals()
        assert order.item_list[0]["total"] == pytest.approx(159.80)

    async def test_calculate_totals_expoe_a_composicao(self, db_session, order) -> None:
        service = OrderService(db_session)
        order.shipping_cost = Decimal("25.00")

        totals = service.calculate_totals(order)

        assert totals["subtotal"] == Decimal("159.80")
        assert totals["shipping"] == Decimal("25.00")
        assert totals["total"] == Decimal("184.80")

    async def test_contagem_de_itens(self, order) -> None:
        assert order.item_count == 2

    async def test_numero_formatado(self, order) -> None:
        assert order.formatted_number == "#000001"


class TestOrderCreation:
    """Criação a partir do carrinho."""

    async def test_cria_rascunho_do_carrinho(
        self, db_session, store, customer, conversation_with_cart
    ) -> None:
        service = OrderService(db_session)

        created = await service.create_draft_order(
            store_id=store.id, customer=customer, conversation=conversation_with_cart
        )

        assert created.status is OrderStatus.DRAFT
        assert created.order_number == 1
        assert created.subtotal == Decimal("159.80")

    async def test_carrinho_vazio_e_recusado(
        self, db_session, store, customer, conversation
    ) -> None:
        service = OrderService(db_session)

        with pytest.raises(ValidationError):
            await service.create_draft_order(
                store_id=store.id, customer=customer, conversation=conversation
            )

    async def test_numeracao_sequencial_por_loja(
        self, db_session, store, customer, conversation_with_cart, order
    ) -> None:
        service = OrderService(db_session)

        segundo = await service.create_draft_order(
            store_id=store.id, customer=customer, conversation=conversation_with_cart
        )

        assert segundo.order_number == order.order_number + 1


class TestOrderItems:
    """Inclusão e remoção de itens."""

    async def test_adiciona_novo_item(self, db_session, order, products) -> None:
        service = OrderService(db_session)

        await service.add_item(order, product=products[1], quantity=1)

        assert len(order.item_list) == 2

    async def test_adicionar_o_mesmo_item_incrementa(self, db_session, order, product) -> None:
        service = OrderService(db_session)

        await service.add_item(
            order, product=product, quantity=1, attributes={"cor": "preto", "tamanho": "M"}
        )

        assert len(order.item_list) == 1
        assert order.item_list[0]["quantity"] == 3

    async def test_variacao_diferente_vira_linha_nova(self, db_session, order, product) -> None:
        service = OrderService(db_session)

        await service.add_item(
            order, product=product, quantity=1, attributes={"cor": "branco", "tamanho": "G"}
        )

        assert len(order.item_list) == 2

    async def test_quantidade_acima_do_estoque_falha(self, db_session, order, product) -> None:
        service = OrderService(db_session)

        with pytest.raises(OutOfStockError):
            await service.add_item(order, product=product, quantity=999)

    async def test_remove_item_inteiro(self, db_session, order, product) -> None:
        service = OrderService(db_session)

        await service.remove_item(order, product_id=product.id)

        assert order.item_list == []
        assert order.total == Decimal("0.00")

    async def test_remove_parcialmente(self, db_session, order, product) -> None:
        service = OrderService(db_session)

        await service.remove_item(order, product_id=product.id, quantity=1)

        assert order.item_list[0]["quantity"] == 1
        assert order.subtotal == Decimal("79.90")

    async def test_remover_item_inexistente_falha(self, db_session, order) -> None:
        import uuid

        service = OrderService(db_session)

        with pytest.raises(NotFoundError):
            await service.remove_item(order, product_id=uuid.uuid4())

    async def test_pedido_fechado_nao_aceita_alteracao(self, db_session, order, product) -> None:
        service = OrderService(db_session)
        order.status = OrderStatus.PAID

        with pytest.raises(OrderNotEditableError):
            await service.add_item(order, product=product, quantity=1)


class TestCoupons:
    """Aplicação de cupons de desconto."""

    async def test_cupom_percentual(self, db_session, order, coupon) -> None:
        service = OrderService(db_session)

        applied, message = await service.apply_discount(order, "BEMVINDO10")

        assert applied is True
        assert order.discount == Decimal("15.98")
        assert "economizou" in message

    async def test_cupom_inexistente(self, db_session, order) -> None:
        service = OrderService(db_session)

        applied, message = await service.apply_discount(order, "NAOEXISTE")

        assert applied is False
        assert "não existe" in message

    async def test_cupom_expirado(self, db_session, order, coupon) -> None:
        service = OrderService(db_session)
        coupon.valid_until = date.today() - timedelta(days=1)
        await db_session.flush()

        applied, message = await service.apply_discount(order, coupon.code)

        assert applied is False
        assert "expirado" in message.lower()

    async def test_cupom_esgotado(self, db_session, order, coupon) -> None:
        service = OrderService(db_session)
        coupon.usage_limit = 5
        coupon.usage_count = 5
        await db_session.flush()

        applied, _ = await service.apply_discount(order, coupon.code)

        assert applied is False

    async def test_pedido_abaixo_do_minimo(self, db_session, order, coupon) -> None:
        service = OrderService(db_session)
        coupon.min_order_value = Decimal("500.00")
        await db_session.flush()

        applied, message = await service.apply_discount(order, coupon.code)

        assert applied is False
        assert "a partir de" in message

    async def test_teto_de_desconto_respeitado(self, db_session, order, coupon) -> None:
        coupon.discount_value = Decimal("90.00")
        coupon.max_discount = Decimal("20.00")

        assert coupon.compute_discount(order.subtotal) == Decimal("20.00")

    async def test_desconto_fixo(self, db_session, order, coupon) -> None:
        coupon.discount_type = "fixed"
        coupon.discount_value = Decimal("30.00")
        coupon.max_discount = None

        assert coupon.compute_discount(order.subtotal) == Decimal("30.00")

    async def test_codigo_normalizado_para_maiusculas(self, db_session, order, coupon) -> None:
        service = OrderService(db_session)

        applied, _ = await service.apply_discount(order, "bemvindo10")

        assert applied is True


class TestOrderLifecycle:
    """Transições de status e efeitos sobre o estoque."""

    @pytest.mark.parametrize(
        ("de", "para", "permitido"),
        [
            (OrderStatus.DRAFT, OrderStatus.RESERVED, True),
            (OrderStatus.DRAFT, OrderStatus.PAID, False),
            (OrderStatus.PENDING_PAYMENT, OrderStatus.PAID, True),
            (OrderStatus.PAID, OrderStatus.PROCESSING, True),
            (OrderStatus.PROCESSING, OrderStatus.SHIPPED, True),
            (OrderStatus.SHIPPED, OrderStatus.DELIVERED, True),
            (OrderStatus.DELIVERED, OrderStatus.PROCESSING, False),
            (OrderStatus.CANCELLED, OrderStatus.PAID, False),
        ],
    )
    async def test_transicoes_de_status(self, order, de, para, permitido) -> None:
        order.status = de
        assert order.can_transition_to(para) is permitido

    async def test_confirmar_reserva_estoque(self, db_session, order, product) -> None:
        service = OrderService(db_session)

        await service.confirm_order(order)

        assert order.status is OrderStatus.PENDING_PAYMENT
        assert product.reserved_quantity == 2

    async def test_confirmar_sem_itens_falha(self, db_session, order) -> None:
        service = OrderService(db_session)
        order.items = []

        with pytest.raises(ValidationError):
            await service.confirm_order(order)

    async def test_confirmar_sem_endereco_falha(self, db_session, order) -> None:
        service = OrderService(db_session)
        order.shipping_address = {}

        with pytest.raises(ValidationError):
            await service.confirm_order(order)

    async def test_pagamento_baixa_estoque(self, db_session, order, product) -> None:
        service = OrderService(db_session)
        await service.confirm_order(order)
        estoque = product.stock_quantity

        await service.mark_as_paid(order, payment_external_id="mp-123")

        assert order.status is OrderStatus.PAID
        assert order.payment_status is PaymentStatus.APPROVED
        assert order.paid_at is not None
        assert product.stock_quantity == estoque - 2

    async def test_marcar_pago_e_idempotente(self, db_session, order, product) -> None:
        """Webhooks são reentregues; a segunda vez não pode baixar de novo."""
        service = OrderService(db_session)
        await service.confirm_order(order)
        await service.mark_as_paid(order)
        estoque = product.stock_quantity

        await service.mark_as_paid(order)

        assert product.stock_quantity == estoque

    async def test_pagamento_atualiza_historico_do_cliente(
        self, db_session, order, customer
    ) -> None:
        service = OrderService(db_session)
        await service.confirm_order(order)

        await service.mark_as_paid(order)

        assert customer.total_orders == 1
        assert float(customer.total_spent) == pytest.approx(159.80)

    async def test_cancelar_libera_reserva(self, db_session, order, product) -> None:
        service = OrderService(db_session)
        await service.confirm_order(order)
        assert product.reserved_quantity == 2

        await service.cancel_order(order, reason="Desistência")

        assert order.status is OrderStatus.CANCELLED
        assert product.reserved_quantity == 0

    async def test_cancelar_pago_devolve_estoque(self, db_session, order, product) -> None:
        service = OrderService(db_session)
        await service.confirm_order(order)
        await service.mark_as_paid(order)
        estoque = product.stock_quantity

        await service.cancel_order(order, reason="Arrependimento")

        assert product.stock_quantity == estoque + 2

    async def test_cancelar_entregue_falha(self, db_session, order) -> None:
        service = OrderService(db_session)
        order.status = OrderStatus.DELIVERED

        with pytest.raises(BusinessRuleError):
            await service.cancel_order(order)

    async def test_registro_de_rastreio_marca_enviado(self, db_session, order) -> None:
        service = OrderService(db_session)
        order.status = OrderStatus.PROCESSING

        await service.set_tracking(order, tracking_code="br123456789br")

        assert order.tracking_code == "BR123456789BR"
        assert order.status is OrderStatus.SHIPPED
        assert order.shipped_at is not None

    async def test_transicao_invalida_de_status_falha(self, db_session, order) -> None:
        service = OrderService(db_session)

        with pytest.raises(BusinessRuleError):
            await service.update_status(order, OrderStatus.DELIVERED)


class TestPaymentMethod:
    """Escolha da forma de pagamento."""

    async def test_metodo_habilitado_e_aceito(self, db_session, order, store) -> None:
        service = OrderService(db_session)

        await service.set_payment_method(order, PaymentMethod.PIX, store=store)

        assert order.payment_method is PaymentMethod.PIX

    async def test_metodo_nao_habilitado_e_recusado(self, db_session, order, store) -> None:
        service = OrderService(db_session)
        store.payment_methods = {"pix": True}

        with pytest.raises(BusinessRuleError) as exc:
            await service.set_payment_method(order, PaymentMethod.BOLETO, store=store)

        assert "não aceita" in exc.value.message

    async def test_pagamento_expirado_e_detectado(self, order) -> None:
        from datetime import UTC, datetime

        order.payment_expires_at = datetime.now(UTC) - timedelta(minutes=5)
        assert order.payment_expired is True

    async def test_pagamento_aprovado_nunca_expira(self, order) -> None:
        from datetime import UTC, datetime

        order.payment_expires_at = datetime.now(UTC) - timedelta(minutes=5)
        order.payment_status = PaymentStatus.APPROVED

        assert order.payment_expired is False


class TestOrderSummary:
    """Mensagem de resumo enviada ao cliente."""

    async def test_resumo_contem_os_dados_essenciais(self, order) -> None:
        message = OrderService.generate_order_summary_message(order)

        assert "#000001" in message
        assert "Camiseta Básica Algodão" in message
        assert "R$ 159,80" in message
        assert "Avenida Paulista" in message

    async def test_resumo_mostra_desconto_e_cupom(self, order) -> None:
        order.discount = Decimal("15.98")
        order.coupon_code = "BEMVINDO10"
        order.recalculate_totals()

        message = OrderService.generate_order_summary_message(order)

        assert "BEMVINDO10" in message
        assert "-R$ 15,98" in message

    async def test_resumo_indica_frete_gratis(self, order) -> None:
        from app.utils.constants import ShippingMethod

        order.shipping_method = ShippingMethod.FREE
        order.shipping_cost = Decimal("0")

        message = OrderService.generate_order_summary_message(order)

        assert "Grátis" in message
