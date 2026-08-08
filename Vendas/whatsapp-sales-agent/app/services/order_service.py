"""Serviço de pedidos: montagem do carrinho, totais, endereço, pagamento e status."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.exceptions import (
    BusinessRuleError,
    NotFoundError,
    OrderNotEditableError,
    OutOfStockError,
    ValidationError,
)
from app.core.logging import logger
from app.models.analytics import Coupon
from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.order import Order
from app.models.product import Product
from app.services.catalog_service import CatalogService
from app.services.shipping_service import ShippingOption, ShippingService
from app.utils.constants import (
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    ShippingMethod,
)
from app.utils.formatters import format_address, format_currency, format_order_items
from app.utils.validators import validate_address, validate_cep

if TYPE_CHECKING:
    from app.models.store import Store


class OrderService:
    """Regras de negócio de pedidos.

    Todos os métodos filtram por ``store_id``; um pedido de outra loja é
    tratado como inexistente.
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        catalog_service: CatalogService | None = None,
        shipping_service: ShippingService | None = None,
    ) -> None:
        self.session = session
        self.catalog = catalog_service or CatalogService(session)
        self.shipping = shipping_service or ShippingService()

    # -------------------------------------------------------------- criação
    async def create_draft_order(
        self,
        *,
        store_id: uuid.UUID,
        customer: Customer,
        conversation: Conversation | None = None,
        items: list[dict[str, Any]] | None = None,
    ) -> Order:
        """Cria um pedido em rascunho a partir do carrinho da conversa.

        Args:
            store_id: Loja do pedido.
            customer: Cliente comprador.
            conversation: Conversa de origem (fonte do carrinho).
            items: Itens explícitos; usa o carrinho da conversa se omitido.

        Returns:
            O pedido criado, já com totais calculados.

        Raises:
            ValidationError: Quando não há itens para o pedido.
        """
        cart_items = (
            items if items is not None else (conversation.cart_items if conversation else [])
        )
        if not cart_items:
            raise ValidationError("Não é possível criar um pedido sem itens")

        order = Order(
            store_id=store_id,
            customer_id=customer.id,
            conversation_id=conversation.id if conversation else None,
            order_number=await self._next_order_number(store_id),
            status=OrderStatus.DRAFT,
            items=[self._normalize_item(item) for item in cart_items],
            shipping_address=dict(customer.address or {}),
        )
        order.recalculate_totals()

        self.session.add(order)
        await self.session.flush()

        logger.info(
            "Pedido rascunho criado",
            store_id=str(store_id),
            order=order.formatted_number,
            items=len(order.item_list),
            total=float(order.total),
        )
        return order

    async def _next_order_number(self, store_id: uuid.UUID) -> int:
        """Calcula o próximo número sequencial da loja.

        A unicidade real é garantida pela constraint
        ``uq_orders_store_number``; em caso de corrida, o retry do chamador
        recalcula o número.
        """
        result = await self.session.execute(
            select(func.coalesce(func.max(Order.order_number), 0)).where(Order.store_id == store_id)
        )
        return int(result.scalar_one()) + 1

    @staticmethod
    def _normalize_item(item: dict[str, Any]) -> dict[str, Any]:
        """Padroniza a estrutura de um item de pedido."""
        quantity = max(1, int(item.get("quantity", 1)))
        unit_price = float(item.get("unit_price", 0))
        return {
            "product_id": str(item.get("product_id", "")),
            "name": str(item.get("name", "Item")),
            "sku": str(item.get("sku", "")),
            "quantity": quantity,
            "unit_price": round(unit_price, 2),
            "total": round(unit_price * quantity, 2),
            "attributes": dict(item.get("attributes") or {}),
            "weight_grams": int(item.get("weight_grams") or 0),
            "dimensions": dict(item.get("dimensions") or {}),
        }

    # ---------------------------------------------------------------- itens
    async def add_item(
        self,
        order: Order,
        *,
        product: Product,
        quantity: int = 1,
        attributes: dict[str, Any] | None = None,
    ) -> Order:
        """Adiciona (ou incrementa) um item no pedido.

        Raises:
            OrderNotEditableError: Pedido já fechado.
            OutOfStockError: Estoque insuficiente para a quantidade final.
        """
        self._ensure_editable(order)
        if quantity < 1:
            raise ValidationError("A quantidade deve ser ao menos 1")

        wanted_attributes = attributes or {}
        items = order.item_list

        existing = next(
            (
                item
                for item in items
                if item.get("product_id") == str(product.id)
                and (item.get("attributes") or {}) == wanted_attributes
            ),
            None,
        )
        final_quantity = (existing["quantity"] + quantity) if existing else quantity

        available, reason = await self.catalog.check_stock(
            order.store_id, product.id, quantity=final_quantity, attributes=wanted_attributes
        )
        if not available:
            raise OutOfStockError(
                product.name, requested=final_quantity, available=product.available_quantity
            )

        if existing:
            existing["quantity"] = final_quantity
            existing["total"] = round(existing["unit_price"] * final_quantity, 2)
        else:
            items.append(
                self._normalize_item(
                    {
                        "product_id": str(product.id),
                        "name": product.name,
                        "sku": product.sku,
                        "quantity": quantity,
                        "unit_price": float(product.sale_price),
                        "attributes": wanted_attributes,
                        "weight_grams": product.weight_grams or 0,
                        "dimensions": product.dimensions or {},
                    }
                )
            )

        order.items = items
        order.recalculate_totals()
        await self.session.flush()

        logger.info(
            "Item adicionado ao pedido",
            order=order.formatted_number,
            product=product.name,
            quantity=quantity,
        )
        return order

    async def remove_item(
        self,
        order: Order,
        *,
        product_id: uuid.UUID | str,
        quantity: int | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> Order:
        """Remove um item do pedido, total ou parcialmente.

        Args:
            order: Pedido a alterar.
            product_id: Produto a remover.
            quantity: Unidades a remover; ``None`` remove o item inteiro.
            attributes: Variação específica a remover.
        """
        self._ensure_editable(order)

        target_id = str(product_id)
        remaining: list[dict[str, Any]] = []
        removed = False

        for item in order.item_list:
            matches = item.get("product_id") == target_id and (
                attributes is None or (item.get("attributes") or {}) == attributes
            )
            if not matches or removed:
                remaining.append(item)
                continue

            removed = True
            if quantity is not None and quantity < item["quantity"]:
                item["quantity"] -= quantity
                item["total"] = round(item["unit_price"] * item["quantity"], 2)
                remaining.append(item)

        if not removed:
            raise NotFoundError("Item do pedido", target_id)

        order.items = remaining
        order.recalculate_totals()
        await self.session.flush()

        logger.info("Item removido do pedido", order=order.formatted_number, product=target_id)
        return order

    # ------------------------------------------------------------ descontos
    async def apply_discount(self, order: Order, coupon_code: str) -> tuple[bool, str]:
        """Aplica um cupom de desconto ao pedido.

        Args:
            order: Pedido a descontar.
            coupon_code: Código informado pelo cliente.

        Returns:
            Tupla ``(aplicado, mensagem)``.
        """
        self._ensure_editable(order)

        code = (coupon_code or "").strip().upper()
        if not code:
            return False, "Informe o código do cupom."

        result = await self.session.execute(
            select(Coupon).where(Coupon.store_id == order.store_id, func.upper(Coupon.code) == code)
        )
        coupon = result.scalar_one_or_none()
        if coupon is None:
            return False, f"O cupom {code} não existe. 😕"

        valid, reason = coupon.is_valid_on(date.today())
        if not valid:
            return False, f"{reason}."

        if order.subtotal < coupon.min_order_value:
            return False, (
                f"Este cupom vale para pedidos a partir de "
                f"{format_currency(coupon.min_order_value)}."
            )

        discount = coupon.compute_discount(order.subtotal)
        if discount <= 0:
            return False, "Este cupom não gera desconto neste pedido."

        order.discount = discount
        order.coupon_code = code
        order.recalculate_totals()
        await self.session.flush()

        logger.info(
            "Cupom aplicado",
            order=order.formatted_number,
            coupon=code,
            discount=float(discount),
        )
        return True, f"Cupom aplicado! Você economizou {format_currency(discount)} 🎉"

    def calculate_totals(self, order: Order) -> dict[str, Decimal]:
        """Recalcula e devolve a composição do valor do pedido."""
        total = order.recalculate_totals()
        return {
            "subtotal": order.subtotal,
            "discount": order.discount,
            "shipping": order.shipping_cost,
            "taxes": order.taxes,
            "total": total,
        }

    # ------------------------------------------------------------- endereço
    async def set_shipping_address(
        self,
        order: Order,
        address: dict[str, Any],
        *,
        store: Store,
        auto_select_cheapest: bool = False,
    ) -> tuple[Order, list[ShippingOption]]:
        """Define o endereço de entrega e cota o frete.

        Args:
            order: Pedido a atualizar.
            address: Endereço informado pelo cliente.
            store: Loja (origem e regras de frete).
            auto_select_cheapest: Já aplica a opção mais barata ao pedido.

        Returns:
            Tupla ``(pedido, opções_de_frete)``.

        Raises:
            ValidationError: Endereço incompleto ou CEP inválido.
        """
        self._ensure_editable(order)

        valid, errors = validate_address(address)
        if not valid:
            raise ValidationError("Endereço inválido", details={"errors": errors})

        order.shipping_address = dict(address)
        if not order.billing_address:
            order.billing_address = dict(address)

        options = await self.shipping.calculate_shipping(
            store=store,
            destination_zipcode=str(address["zipcode"]),
            items=order.item_list,
            subtotal=order.subtotal,
        )

        if auto_select_cheapest and options:
            self.set_shipping_option(order, options[0])

        await self.session.flush()
        return order, options

    def set_shipping_option(self, order: Order, option: ShippingOption) -> Order:
        """Aplica uma modalidade de frete ao pedido."""
        order.shipping_cost = option.price
        order.shipping_method = option.method
        order.shipping_carrier = option.carrier
        order.estimated_delivery_date = option.estimated_date
        order.recalculate_totals()
        return order

    # ------------------------------------------------------------ pagamento
    async def set_payment_method(
        self,
        order: Order,
        method: PaymentMethod | str,
        *,
        store: Store,
    ) -> Order:
        """Define a forma de pagamento validando o que a loja aceita.

        Raises:
            BusinessRuleError: Método não habilitado na loja.
        """
        payment_method = PaymentMethod(method) if isinstance(method, str) else method

        enabled = store.enabled_payment_methods
        if enabled and payment_method.value not in enabled:
            raise BusinessRuleError(
                f"A loja não aceita {payment_method.value}. "
                f"Formas disponíveis: {', '.join(enabled)}"
            )

        order.payment_method = payment_method
        order.payment_status = PaymentStatus.PENDING
        await self.session.flush()

        logger.info(
            "Forma de pagamento definida",
            order=order.formatted_number,
            method=payment_method.value,
        )
        return order

    # ------------------------------------------------------------ ciclo
    async def confirm_order(self, order: Order) -> Order:
        """Confirma o pedido e reserva o estoque definitivamente.

        Valida a disponibilidade de todos os itens antes de mudar o status —
        confirmar um pedido que não pode ser atendido é pior do que recusá-lo.

        Raises:
            ValidationError: Pedido sem itens ou sem endereço.
            OutOfStockError: Algum item ficou indisponível.
        """
        if not order.item_list:
            raise ValidationError("Pedido sem itens não pode ser confirmado")
        if not order.shipping_address and order.shipping_method is not ShippingMethod.PICKUP:
            raise ValidationError("Informe o endereço de entrega antes de confirmar")

        for item in order.item_list:
            product_id = uuid.UUID(item["product_id"])
            available, reason = await self.catalog.check_stock(
                order.store_id,
                product_id,
                quantity=int(item["quantity"]),
                attributes=item.get("attributes"),
            )
            if not available:
                raise OutOfStockError(item["name"], requested=int(item["quantity"]), available=0)

        for item in order.item_list:
            await self.catalog.reserve_stock(
                order.store_id,
                uuid.UUID(item["product_id"]),
                int(item["quantity"]),
                order_id=order.id,
                attributes=item.get("attributes"),
                minutes=settings.payment_pix_expiration_minutes + 10,
            )

        order.status = OrderStatus.PENDING_PAYMENT
        order.recalculate_totals()
        await self.session.flush()

        logger.info(
            "Pedido confirmado",
            order=order.formatted_number,
            total=float(order.total),
            store_id=str(order.store_id),
        )
        return order

    async def mark_as_paid(self, order: Order, *, payment_external_id: str | None = None) -> Order:
        """Registra o pagamento aprovado e efetiva a baixa de estoque.

        É idempotente: reprocessar o mesmo webhook não baixa o estoque duas vezes.
        """
        if order.payment_status is PaymentStatus.APPROVED:
            logger.info("Pedido já estava pago", order=order.formatted_number)
            return order

        order.payment_status = PaymentStatus.APPROVED
        order.status = OrderStatus.PAID
        order.paid_at = datetime.now(UTC)
        if payment_external_id:
            order.payment_external_id = payment_external_id

        for item in order.item_list:
            await self.catalog.commit_stock(
                order.store_id, uuid.UUID(item["product_id"]), int(item["quantity"])
            )

        customer = await self.session.get(Customer, order.customer_id)
        if customer is not None:
            categories = await self._item_categories(order)
            customer.register_purchase(float(order.total), categories)

        await self.session.flush()
        logger.info(
            "Pagamento confirmado",
            order=order.formatted_number,
            total=float(order.total),
        )
        return order

    async def _item_categories(self, order: Order) -> list[str]:
        """Categorias dos produtos do pedido (para o histórico do cliente)."""
        product_ids = [
            uuid.UUID(item["product_id"]) for item in order.item_list if item.get("product_id")
        ]
        if not product_ids:
            return []
        result = await self.session.execute(
            select(Product.category).where(Product.id.in_(product_ids)).distinct()
        )
        return [row for row in result.scalars().all() if row]

    async def cancel_order(self, order: Order, *, reason: str = "") -> Order:
        """Cancela o pedido devolvendo o estoque comprometido.

        Raises:
            BusinessRuleError: Status não permite cancelamento.
        """
        if not order.can_transition_to(OrderStatus.CANCELLED):
            raise BusinessRuleError(
                f"Pedido {order.formatted_number} não pode ser cancelado no status "
                f"'{order.status.value}'"
            )

        if order.status is OrderStatus.PAID:
            for item in order.item_list:
                await self.catalog.restore_stock(
                    order.store_id, uuid.UUID(item["product_id"]), int(item["quantity"])
                )
        else:
            from app.models.handoff import StockReservation

            result = await self.session.execute(
                select(StockReservation).where(
                    StockReservation.order_id == order.id,
                    StockReservation.released_at.is_(None),
                )
            )
            for reservation in result.scalars().all():
                await self.catalog.release_reservation(reservation.id)

        order.status = OrderStatus.CANCELLED
        order.cancellation_reason = reason[:500] or "Cancelado pelo cliente"
        await self.session.flush()

        logger.info("Pedido cancelado", order=order.formatted_number, reason=reason[:100])
        return order

    async def update_status(
        self, order: Order, status: OrderStatus, *, note: str | None = None
    ) -> Order:
        """Atualiza o status validando a transição.

        Raises:
            BusinessRuleError: Transição não permitida.
        """
        if not order.can_transition_to(status):
            raise BusinessRuleError(f"Transição inválida: {order.status.value} -> {status.value}")

        order.status = status
        if status is OrderStatus.SHIPPED and order.shipped_at is None:
            order.shipped_at = datetime.now(UTC)
        elif status is OrderStatus.DELIVERED and order.delivered_at is None:
            order.delivered_at = datetime.now(UTC)

        if note:
            order.notes = f"{order.notes}\n{note}" if order.notes else note

        await self.session.flush()
        logger.info(
            "Status do pedido atualizado", order=order.formatted_number, status=status.value
        )
        return order

    async def set_tracking(
        self, order: Order, *, tracking_code: str, tracking_url: str | None = None
    ) -> Order:
        """Registra o código de rastreio e marca o pedido como enviado."""
        order.tracking_code = tracking_code.strip().upper()
        order.tracking_url = tracking_url or (
            f"https://rastreamento.correios.com.br/app/index.php?objeto={order.tracking_code}"
        )
        if order.can_transition_to(OrderStatus.SHIPPED):
            order.status = OrderStatus.SHIPPED
            order.shipped_at = datetime.now(UTC)
        await self.session.flush()
        return order

    # -------------------------------------------------------------- leitura
    async def get_order(self, store_id: uuid.UUID, order_id: uuid.UUID) -> Order | None:
        """Busca um pedido dentro da loja."""
        result = await self.session.execute(
            select(Order).where(Order.id == order_id, Order.store_id == store_id)
        )
        return result.scalar_one_or_none()

    async def get_order_by_number(self, store_id: uuid.UUID, number: int) -> Order | None:
        """Busca um pedido pelo número sequencial da loja."""
        result = await self.session.execute(
            select(Order).where(Order.store_id == store_id, Order.order_number == number)
        )
        return result.scalar_one_or_none()

    async def get_customer_orders(
        self, store_id: uuid.UUID, customer_id: uuid.UUID, *, limit: int = 10
    ) -> list[Order]:
        """Pedidos de um cliente, do mais recente ao mais antigo."""
        result = await self.session.execute(
            select(Order)
            .where(Order.store_id == store_id, Order.customer_id == customer_id)
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_active_order(
        self, store_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Order | None:
        """Pedido em aberto de uma conversa (rascunho ou aguardando pagamento)."""
        result = await self.session.execute(
            select(Order)
            .where(
                Order.store_id == store_id,
                Order.conversation_id == conversation_id,
                Order.status.in_(
                    [OrderStatus.DRAFT, OrderStatus.RESERVED, OrderStatus.PENDING_PAYMENT]
                ),
            )
            .order_by(Order.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_order_status(self, store_id: uuid.UUID, order_id: uuid.UUID) -> dict[str, Any]:
        """Situação completa do pedido, incluindo rastreio ao vivo.

        Raises:
            NotFoundError: Pedido inexistente na loja.
        """
        order = await self.get_order(store_id, order_id)
        if order is None:
            raise NotFoundError("Pedido", order_id)

        status: dict[str, Any] = {
            "order": order.to_context(),
            "status": order.status.value,
            "payment_status": order.payment_status.value,
            "estimated_delivery": (
                order.estimated_delivery_date.isoformat() if order.estimated_delivery_date else None
            ),
            "tracking": None,
        }

        if order.tracking_code:
            info = await self.shipping.get_tracking_info(order.tracking_code)
            status["tracking"] = {
                "code": info.code,
                "status": info.status,
                "delivered": info.delivered,
                "url": info.url,
            }
        return status

    async def find_abandoned_carts(self, *, hours: int | None = None) -> list[Order]:
        """Pedidos em rascunho parados há mais de N horas (follow-up)."""
        threshold = datetime.now(UTC) - timedelta(hours=hours or settings.cart_abandonment_hours)
        result = await self.session.execute(
            select(Order).where(
                Order.status == OrderStatus.DRAFT,
                Order.updated_at < threshold,
                Order.updated_at > threshold - timedelta(days=7),
            )
        )
        return list(result.scalars().all())

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _ensure_editable(order: Order) -> None:
        """Impede alterações em pedidos já fechados."""
        if not order.is_editable:
            raise OrderNotEditableError(order.formatted_number, order.status.value)

    @staticmethod
    def generate_order_summary_message(order: Order, *, currency: str = "BRL") -> str:
        """Monta o resumo do pedido formatado para o WhatsApp."""
        lines = [
            f"🧾 *Resumo do pedido {order.formatted_number}*",
            "",
            format_order_items(order.item_list),
            "",
            f"Subtotal: {format_currency(order.subtotal, currency)}",
        ]

        if order.discount > 0:
            label = f" (cupom {order.coupon_code})" if order.coupon_code else ""
            lines.append(f"Desconto{label}: -{format_currency(order.discount, currency)}")

        if order.shipping_cost > 0:
            carrier = f" ({order.shipping_carrier})" if order.shipping_carrier else ""
            lines.append(f"Frete{carrier}: {format_currency(order.shipping_cost, currency)}")
        elif order.shipping_method is not None:
            lines.append("Frete: *Grátis* 🎁")

        if order.taxes > 0:
            lines.append(f"Taxas: {format_currency(order.taxes, currency)}")

        lines.append(f"*Total: {format_currency(order.total, currency)}*")

        if order.shipping_address:
            lines.extend(["", "📍 *Entrega em:*", format_address(order.shipping_address)])

        if order.estimated_delivery_date:
            from app.utils.formatters import format_date

            lines.append(f"Previsão: {format_date(order.estimated_delivery_date)}")

        lines.extend(["", "Posso confirmar o pedido? 😊"])
        return "\n".join(lines)

    @staticmethod
    def validate_zipcode(zipcode: str) -> bool:
        """Valida o CEP informado pelo cliente."""
        return validate_cep(zipcode)
