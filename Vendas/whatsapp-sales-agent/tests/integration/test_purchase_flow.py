"""Testes de integração do fluxo de compra: carrinho → frete → pagamento → envio."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from app.services.order_service import OrderService
from app.services.payment_service import PaymentResult, PaymentService
from app.services.shipping_service import ShippingService
from app.utils.constants import (
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    ShippingMethod,
)

pytestmark = pytest.mark.integration


class TestShippingCalculation:
    """Cotação de frete com e sem o transportador disponível."""

    async def test_estimativa_local_quando_api_indisponivel(
        self, store, conversation_with_cart
    ) -> None:
        """Perder a venda porque a transportadora caiu é o pior desfecho."""
        service = ShippingService()

        options = await service.calculate_shipping(
            store=store,
            destination_zipcode="01310100",
            items=conversation_with_cart.cart_items,
            subtotal=Decimal("159.80"),
        )

        assert options
        assert all(option.is_estimate for option in options)
        assert options == sorted(options, key=lambda o: (o.price, o.delivery_days))
        await service.aclose()

    async def test_frete_gratis_acima_do_limite(self, store, conversation_with_cart) -> None:
        service = ShippingService()

        options = await service.calculate_shipping(
            store=store,
            destination_zipcode="01310100",
            items=conversation_with_cart.cart_items,
            subtotal=Decimal("500.00"),
        )

        assert options[0].price == Decimal("0.00")
        assert options[0].method is ShippingMethod.FREE
        await service.aclose()

    async def test_cep_invalido_e_recusado(self, store) -> None:
        from app.core.exceptions import ValidationError

        service = ShippingService()

        with pytest.raises(ValidationError):
            await service.calculate_shipping(store=store, destination_zipcode="123", items=[])
        await service.aclose()

    async def test_regioes_distantes_custam_mais(self, store, conversation_with_cart) -> None:
        service = ShippingService()

        sudeste = await service.calculate_shipping(
            store=store,
            destination_zipcode="01310100",
            items=conversation_with_cart.cart_items,
        )
        norte = await service.calculate_shipping(
            store=store,
            destination_zipcode="69900000",
            items=conversation_with_cart.cart_items,
        )

        assert norte[0].price > sudeste[0].price
        await service.aclose()

    async def test_formatacao_para_whatsapp(self, store, conversation_with_cart) -> None:
        service = ShippingService()
        options = await service.calculate_shipping(
            store=store,
            destination_zipcode="01310100",
            items=conversation_with_cart.cart_items,
        )

        message = ShippingService.format_shipping_options(options)

        assert "Opções de entrega" in message
        assert "R$" in message
        assert "dias úteis" in message
        await service.aclose()

    async def test_prazo_pula_finais_de_semana(self) -> None:
        from datetime import UTC, datetime

        # 2026-01-05 é uma segunda-feira.
        segunda = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)

        entrega = ShippingService.estimate_delivery_date(5, start=segunda)

        # 5 dias úteis a partir de segunda cai na segunda seguinte (7 corridos).
        assert entrega.weekday() < 5
        assert (entrega - segunda).days == 7


class TestOrderWithShipping:
    """Endereço e frete aplicados ao pedido."""

    async def test_endereco_valido_cota_o_frete(self, db_session, store, order, customer) -> None:
        service = OrderService(db_session)

        updated, options = await service.set_shipping_address(
            order, dict(customer.address), store=store
        )

        assert options
        assert updated.shipping_address["zipcode"] == "01310100"
        await service.shipping.aclose()

    async def test_endereco_incompleto_e_recusado(self, db_session, store, order) -> None:
        from app.core.exceptions import ValidationError

        service = OrderService(db_session)

        with pytest.raises(ValidationError):
            await service.set_shipping_address(order, {"zipcode": "01310100"}, store=store)
        await service.shipping.aclose()

    async def test_opcao_mais_barata_aplicada_automaticamente(
        self, db_session, store, order, customer
    ) -> None:
        service = OrderService(db_session)

        updated, options = await service.set_shipping_address(
            order, dict(customer.address), store=store, auto_select_cheapest=True
        )

        assert updated.shipping_cost == options[0].price
        assert updated.total == updated.subtotal + updated.shipping_cost
        await service.shipping.aclose()


class TestPaymentFlow:
    """Geração e confirmação de cobrança."""

    async def test_pix_preenche_o_pedido(self, db_session, store, order, customer) -> None:
        service = OrderService(db_session)
        await service.set_payment_method(order, PaymentMethod.PIX, store=store)
        await service.confirm_order(order)

        fake_result = PaymentResult(
            success=True,
            external_id="mp-12345",
            status=PaymentStatus.PENDING,
            method=PaymentMethod.PIX,
            amount=order.total,
            qr_code="00020126580014BR.GOV.BCB.PIX",
            qr_code_base64="aGVsbG8=",
        )

        with patch.object(
            PaymentService, "create_pix_payment", new=AsyncMock(return_value=fake_result)
        ):
            async with PaymentService() as payments:
                result = await payments.create_pix_payment(order)

        order.payment_external_id = result.external_id
        order.payment_qr_code = result.qr_code
        await db_session.flush()

        assert order.status is OrderStatus.PENDING_PAYMENT
        assert order.payment_qr_code.startswith("00020126")

    async def test_mensagem_do_pix_traz_o_copia_e_cola(self, order) -> None:
        result = PaymentResult(
            success=True,
            status=PaymentStatus.PENDING,
            amount=Decimal("159.80"),
            qr_code="00020126580014BR.GOV.BCB.PIX",
        )

        message = PaymentService.format_pix_message(result, order.formatted_number)

        assert "00020126580014BR.GOV.BCB.PIX" in message
        assert "R$ 159,80" in message
        assert "#000001" in message

    async def test_falha_na_cobranca_gera_mensagem_alternativa(self, order) -> None:
        result = PaymentResult(success=False, error="provedor indisponível")

        message = PaymentService.format_pix_message(result, order.formatted_number)

        assert "outra forma de pagamento" in message

    async def test_valor_zero_e_recusado(self, db_session, order) -> None:
        from app.core.exceptions import ValidationError

        order.items = []
        order.recalculate_totals()

        async with PaymentService() as payments:
            with pytest.raises(ValidationError):
                await payments.create_pix_payment(order)

    async def test_boleto_exige_cpf(self, db_session, order) -> None:
        from app.core.exceptions import ValidationError

        async with PaymentService() as payments:
            with pytest.raises(ValidationError):
                await payments.create_boleto_payment(order, payer_cpf=None)

    async def test_cartao_exige_token(self, db_session, order) -> None:
        from app.core.exceptions import ValidationError

        async with PaymentService() as payments:
            with pytest.raises(ValidationError):
                await payments.create_card_payment(order, card_token="")

    @pytest.mark.parametrize(
        ("detalhe", "trecho"),
        [
            ("cc_rejected_insufficient_amount", "limite insuficiente"),
            ("cc_rejected_bad_filled_security_code", "Código de segurança"),
            ("desconhecido", "não aprovado"),
        ],
    )
    def test_traducao_das_recusas(self, detalhe: str, trecho: str) -> None:
        assert trecho in PaymentService._describe_rejection(detalhe)


class TestEndToEndPurchase:
    """Jornada completa: carrinho → pedido → frete → pagamento → entrega."""

    async def test_jornada_completa(
        self, db_session, store, customer, conversation_with_cart, product, coupon
    ) -> None:
        service = OrderService(db_session)

        # 1) Pedido a partir do carrinho.
        order = await service.create_draft_order(
            store_id=store.id, customer=customer, conversation=conversation_with_cart
        )
        assert order.subtotal == Decimal("159.80")

        # 2) Cupom de desconto.
        applied, _ = await service.apply_discount(order, coupon.code)
        assert applied is True
        assert order.discount == Decimal("15.98")

        # 3) Endereço e frete.
        _, options = await service.set_shipping_address(
            order, dict(customer.address), store=store, auto_select_cheapest=True
        )
        assert options

        # 4) Forma de pagamento e confirmação (reserva o estoque).
        await service.set_payment_method(order, PaymentMethod.PIX, store=store)
        await service.confirm_order(order)
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert product.reserved_quantity == 2

        # 5) Pagamento aprovado (baixa o estoque).
        estoque_antes = product.stock_quantity
        await service.mark_as_paid(order, payment_external_id="mp-999")
        assert order.status is OrderStatus.PAID
        assert product.stock_quantity == estoque_antes - 2
        assert customer.total_orders == 1

        # 6) Separação e despacho.
        await service.update_status(order, OrderStatus.PROCESSING)
        await service.set_tracking(order, tracking_code="BR123456789BR")
        assert order.status is OrderStatus.SHIPPED
        assert order.shipped_at is not None

        # 7) Entrega.
        await service.update_status(order, OrderStatus.DELIVERED)
        assert order.status is OrderStatus.DELIVERED
        assert order.delivered_at is not None

        await service.shipping.aclose()

    async def test_cancelamento_no_meio_devolve_o_estoque(
        self, db_session, store, customer, conversation_with_cart, product
    ) -> None:
        service = OrderService(db_session)
        order = await service.create_draft_order(
            store_id=store.id, customer=customer, conversation=conversation_with_cart
        )
        await service.confirm_order(order)
        assert product.reserved_quantity == 2

        await service.cancel_order(order, reason="Cliente desistiu")

        assert order.status is OrderStatus.CANCELLED
        assert product.reserved_quantity == 0
        assert product.available_quantity == product.stock_quantity

    async def test_pedidos_de_lojas_diferentes_sao_isolados(
        self, db_session, store, customer, conversation_with_cart
    ) -> None:
        import uuid

        from app.models.store import Store

        service = OrderService(db_session)
        order = await service.create_draft_order(
            store_id=store.id, customer=customer, conversation=conversation_with_cart
        )

        outra_loja = Store(name="Outra", slug=f"outra-{uuid.uuid4().hex[:6]}")
        db_session.add(outra_loja)
        await db_session.flush()

        assert await service.get_order(outra_loja.id, order.id) is None
        assert await service.get_order(store.id, order.id) is not None

    async def test_pedido_ativo_da_conversa(
        self, db_session, store, customer, conversation_with_cart
    ) -> None:
        service = OrderService(db_session)
        created = await service.create_draft_order(
            store_id=store.id, customer=customer, conversation=conversation_with_cart
        )

        found = await service.get_active_order(store.id, conversation_with_cart.id)

        assert found is not None
        assert found.id == created.id

    async def test_carrinho_abandonado_e_detectado(
        self, db_session, store, customer, conversation_with_cart
    ) -> None:
        from datetime import UTC, datetime, timedelta

        service = OrderService(db_session)
        order = await service.create_draft_order(
            store_id=store.id, customer=customer, conversation=conversation_with_cart
        )
        order.updated_at = datetime.now(UTC) - timedelta(hours=30)
        await db_session.flush()

        abandonados = await service.find_abandoned_carts()

        assert order.id in {item.id for item in abandonados}
