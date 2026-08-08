"""CRUD e operações de pedidos."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query, status
from sqlalchemy import func, select

from app.api.deps import (
    AttendantUser,
    CatalogServiceDep,
    CurrentStore,
    DBSession,
    ManagerUser,
    OrderServiceDep,
    Pagination,
    ReadOnlyUser,
)
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import logger
from app.models.customer import Customer
from app.models.order import Order
from app.schemas.common import MessageResponse, PaginatedResponse
from app.schemas.order import (
    AddItemRequest,
    ApplyCouponRequest,
    OrderCreate,
    OrderResponse,
    OrderStatusResponse,
    OrderUpdate,
    PaymentResponse,
    RemoveItemRequest,
    SetPaymentRequest,
    ShippingOptionResponse,
    ShippingQuoteRequest,
    TrackingUpdateRequest,
)
from app.services.payment_service import PaymentService
from app.utils.constants import OrderStatus, PaymentMethod

router = APIRouter(prefix="/orders", tags=["pedidos"])


@router.get("", response_model=PaginatedResponse[OrderResponse], summary="Lista pedidos")
async def list_orders(
    session: DBSession,
    store: CurrentStore,
    pagination: Pagination,
    _user: ReadOnlyUser,
    order_status: Annotated[OrderStatus | None, Query(alias="status")] = None,
    customer_id: Annotated[uuid.UUID | None, Query()] = None,
) -> PaginatedResponse[OrderResponse]:
    """Lista os pedidos da loja, do mais recente ao mais antigo."""
    conditions = [Order.store_id == store.id]
    if order_status is not None:
        conditions.append(Order.status == order_status)
    if customer_id is not None:
        conditions.append(Order.customer_id == customer_id)

    total = (await session.execute(select(func.count(Order.id)).where(*conditions))).scalar_one()

    result = await session.execute(
        select(Order)
        .where(*conditions)
        .order_by(Order.created_at.desc())
        .offset(pagination["offset"])
        .limit(pagination["page_size"])
    )

    return PaginatedResponse.create(
        [OrderResponse.model_validate(order) for order in result.scalars().all()],
        total=int(total),
        page=pagination["page"],
        page_size=pagination["page_size"],
    )


@router.get("/{order_id}", response_model=OrderResponse, summary="Detalha um pedido")
async def get_order(
    order_id: uuid.UUID,
    store: CurrentStore,
    orders: OrderServiceDep,
    _user: ReadOnlyUser,
) -> OrderResponse:
    """Retorna um pedido da loja."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)
    return OrderResponse.model_validate(order)


@router.get(
    "/{order_id}/status",
    response_model=OrderStatusResponse,
    summary="Situação do pedido com rastreio",
)
async def get_order_status(
    order_id: uuid.UUID,
    store: CurrentStore,
    orders: OrderServiceDep,
    _user: ReadOnlyUser,
) -> OrderStatusResponse:
    """Situação do pedido consultando o rastreio ao vivo."""
    data = await orders.get_order_status(store.id, order_id)
    return OrderStatusResponse.model_validate(data)


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Cria um pedido",
)
async def create_order(
    payload: OrderCreate,
    session: DBSession,
    store: CurrentStore,
    orders: OrderServiceDep,
    user: AttendantUser,
) -> OrderResponse:
    """Cria um pedido manualmente pelo painel."""
    customer = await session.get(Customer, payload.customer_id)
    if customer is None or customer.store_id != store.id:
        raise NotFoundError("Cliente", payload.customer_id)

    order = await orders.create_draft_order(
        store_id=store.id,
        customer=customer,
        items=[item.model_dump() for item in payload.items],
    )
    if payload.shipping_address:
        order.shipping_address = payload.shipping_address.model_dump()
    if payload.notes:
        order.notes = payload.notes
    await session.flush()

    logger.info("Pedido criado pelo painel", order=order.formatted_number, by=user.email)
    return OrderResponse.model_validate(order)


@router.put("/{order_id}", response_model=OrderResponse, summary="Atualiza um pedido")
async def update_order(
    order_id: uuid.UUID,
    payload: OrderUpdate,
    session: DBSession,
    store: CurrentStore,
    orders: OrderServiceDep,
    user: AttendantUser,
) -> OrderResponse:
    """Atualiza campos do pedido, validando a transição de status."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)

    data = payload.model_dump(exclude_unset=True)
    new_status = data.pop("status", None)

    for field, value in data.items():
        setattr(order, field, value)

    if new_status is not None:
        await orders.update_status(order, new_status)

    order.recalculate_totals()
    await session.flush()

    logger.info("Pedido atualizado", order=order.formatted_number, by=user.email)
    return OrderResponse.model_validate(order)


@router.post("/{order_id}/items", response_model=OrderResponse, summary="Adiciona item")
async def add_item(
    order_id: uuid.UUID,
    payload: AddItemRequest,
    store: CurrentStore,
    orders: OrderServiceDep,
    catalog: CatalogServiceDep,
    _user: AttendantUser,
) -> OrderResponse:
    """Inclui um item em um pedido ainda editável."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)

    product = await catalog.get_product_by_id(store.id, payload.product_id)
    if product is None:
        raise NotFoundError("Produto", payload.product_id)

    await orders.add_item(
        order, product=product, quantity=payload.quantity, attributes=payload.attributes
    )
    return OrderResponse.model_validate(order)


@router.delete("/{order_id}/items", response_model=OrderResponse, summary="Remove item")
async def remove_item(
    order_id: uuid.UUID,
    payload: RemoveItemRequest,
    store: CurrentStore,
    orders: OrderServiceDep,
    _user: AttendantUser,
) -> OrderResponse:
    """Remove um item (total ou parcialmente) de um pedido editável."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)

    await orders.remove_item(
        order,
        product_id=payload.product_id,
        quantity=payload.quantity,
        attributes=payload.attributes,
    )
    return OrderResponse.model_validate(order)


@router.post("/{order_id}/coupon", response_model=dict, summary="Aplica um cupom")
async def apply_coupon(
    order_id: uuid.UUID,
    payload: ApplyCouponRequest,
    store: CurrentStore,
    orders: OrderServiceDep,
    _user: AttendantUser,
) -> dict[str, Any]:
    """Aplica um cupom de desconto ao pedido."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)

    applied, message = await orders.apply_discount(order, payload.code)
    return {
        "applied": applied,
        "message": message,
        "order": OrderResponse.model_validate(order).model_dump(mode="json"),
    }


@router.post(
    "/{order_id}/shipping",
    response_model=list[ShippingOptionResponse],
    summary="Cota o frete",
)
async def quote_shipping(
    order_id: uuid.UUID,
    payload: ShippingQuoteRequest,
    store: CurrentStore,
    orders: OrderServiceDep,
    _user: AttendantUser,
) -> list[ShippingOptionResponse]:
    """Calcula as opções de frete para o endereço do pedido."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)

    address = dict(order.shipping_address or {})
    address["zipcode"] = payload.zipcode
    if not address.get("street"):
        raise ValidationError("Cadastre o endereço completo do pedido antes de cotar o frete")

    _, options = await orders.set_shipping_address(
        order, address, store=store, auto_select_cheapest=payload.select_cheapest
    )
    return [ShippingOptionResponse.model_validate(option.to_dict()) for option in options]


@router.post(
    "/{order_id}/payment",
    response_model=PaymentResponse,
    summary="Gera a cobrança do pedido",
)
async def create_payment(
    order_id: uuid.UUID,
    payload: SetPaymentRequest,
    session: DBSession,
    store: CurrentStore,
    orders: OrderServiceDep,
    customer_user: AttendantUser,
) -> PaymentResponse:
    """Confirma o pedido e gera a cobrança na forma escolhida."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)

    customer = await session.get(Customer, order.customer_id)
    if customer is None:
        raise NotFoundError("Cliente", order.customer_id)

    await orders.set_payment_method(order, payload.method, store=store)
    if order.status is OrderStatus.DRAFT:
        await orders.confirm_order(order)

    async with PaymentService() as payments:
        if payload.method is PaymentMethod.PIX:
            result = await payments.create_pix_payment(
                order,
                payer_email=customer.email,
                payer_name=customer.name,
                payer_cpf=customer.cpf,
            )
        elif payload.method is PaymentMethod.BOLETO:
            result = await payments.create_boleto_payment(
                order,
                payer_email=customer.email,
                payer_name=customer.name,
                payer_cpf=customer.cpf,
                address=order.shipping_address,
            )
        else:
            if not payload.card_token:
                raise ValidationError("card_token é obrigatório para pagamento com cartão")
            result = await payments.create_card_payment(
                order,
                card_token=payload.card_token,
                installments=payload.installments,
                payer_email=customer.email,
                payer_cpf=customer.cpf,
            )

    order.payment_external_id = result.external_id
    order.payment_status = result.status
    order.payment_url = result.payment_url
    order.payment_qr_code = result.qr_code
    order.payment_qr_code_base64 = result.qr_code_base64
    order.payment_barcode = result.barcode
    order.payment_expires_at = result.expires_at
    await session.flush()

    logger.info(
        "Cobrança gerada pelo painel",
        order=order.formatted_number,
        method=payload.method.value,
        by=customer_user.email,
    )
    return PaymentResponse.model_validate(
        {
            **result.to_dict(),
            "qr_code": result.qr_code,
            "qr_code_base64": result.qr_code_base64,
            "barcode": result.barcode,
        }
    )


@router.post(
    "/{order_id}/tracking",
    response_model=OrderResponse,
    summary="Registra o rastreio",
)
async def set_tracking(
    order_id: uuid.UUID,
    payload: TrackingUpdateRequest,
    store: CurrentStore,
    orders: OrderServiceDep,
    user: ManagerUser,
) -> OrderResponse:
    """Registra o código de rastreio e notifica o cliente."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)

    await orders.set_tracking(
        order, tracking_code=payload.tracking_code, tracking_url=payload.tracking_url
    )

    if payload.notify_customer:
        try:
            from app.tasks.celery_tasks import send_shipping_update_task

            send_shipping_update_task.delay(str(order.id), payload.tracking_code)
        except Exception as exc:  # noqa: BLE001 - broker indisponível
            logger.error("Falha ao enfileirar aviso de envio", error=str(exc))

    logger.info(
        "Rastreio registrado",
        order=order.formatted_number,
        tracking=payload.tracking_code,
        by=user.email,
    )
    return OrderResponse.model_validate(order)


@router.delete("/{order_id}", response_model=MessageResponse, summary="Cancela um pedido")
async def cancel_order(
    order_id: uuid.UUID,
    store: CurrentStore,
    orders: OrderServiceDep,
    user: ManagerUser,
    reason: Annotated[str, Query(max_length=500)] = "Cancelado pelo painel",
) -> MessageResponse:
    """Cancela o pedido e devolve o estoque comprometido."""
    order = await orders.get_order(store.id, order_id)
    if order is None:
        raise NotFoundError("Pedido", order_id)

    await orders.cancel_order(order, reason=reason)
    logger.info("Pedido cancelado pelo painel", order=order.formatted_number, by=user.email)
    return MessageResponse(message=f"Pedido {order.formatted_number} cancelado")
