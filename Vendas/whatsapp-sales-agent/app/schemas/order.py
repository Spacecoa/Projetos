"""Schemas de pedido e pagamento."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import Field, field_validator

from app.schemas.common import AddressSchema, BaseSchema, TimestampedSchema
from app.utils.constants import OrderStatus, PaymentMethod, PaymentStatus, ShippingMethod


class OrderItemSchema(BaseSchema):
    """Item de um pedido."""

    product_id: str
    name: str
    sku: str = ""
    quantity: int = Field(ge=1)
    unit_price: Decimal = Field(ge=0)
    total: Decimal = Field(default=Decimal("0"), ge=0)
    attributes: dict[str, Any] = Field(default_factory=dict)


class OrderCreate(BaseSchema):
    """Criação manual de pedido pelo painel."""

    customer_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    items: list[OrderItemSchema] = Field(min_length=1)
    shipping_address: AddressSchema | None = None
    notes: str | None = Field(default=None, max_length=1000)


class OrderUpdate(BaseSchema):
    """Atualização parcial de pedido."""

    status: OrderStatus | None = None
    payment_method: PaymentMethod | None = None
    payment_status: PaymentStatus | None = None
    shipping_method: ShippingMethod | None = None
    shipping_carrier: str | None = None
    shipping_cost: Decimal | None = Field(default=None, ge=0)
    tracking_code: str | None = Field(default=None, max_length=64)
    tracking_url: str | None = None
    notes: str | None = Field(default=None, max_length=1000)
    cancellation_reason: str | None = Field(default=None, max_length=500)


class OrderResponse(TimestampedSchema):
    """Pedido retornado pela API."""

    store_id: uuid.UUID
    customer_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    order_number: int
    status: OrderStatus

    items: list[dict[str, Any]] = Field(default_factory=list)
    subtotal: Decimal
    discount: Decimal
    shipping_cost: Decimal
    taxes: Decimal
    total: Decimal
    coupon_code: str | None = None

    shipping_address: dict[str, Any] = Field(default_factory=dict)
    billing_address: dict[str, Any] = Field(default_factory=dict)

    payment_method: PaymentMethod | None = None
    payment_status: PaymentStatus
    payment_url: str | None = None
    payment_expires_at: datetime | None = None
    paid_at: datetime | None = None

    shipping_method: ShippingMethod | None = None
    shipping_carrier: str | None = None
    tracking_code: str | None = None
    tracking_url: str | None = None
    estimated_delivery_date: datetime | None = None
    shipped_at: datetime | None = None
    delivered_at: datetime | None = None

    notes: str | None = None
    cancellation_reason: str | None = None


class AddItemRequest(BaseSchema):
    """Inclusão de item em um pedido aberto."""

    product_id: uuid.UUID
    quantity: int = Field(default=1, ge=1, le=999)
    attributes: dict[str, Any] = Field(default_factory=dict)


class RemoveItemRequest(BaseSchema):
    """Remoção de item de um pedido aberto."""

    product_id: uuid.UUID
    quantity: int | None = Field(default=None, ge=1)
    attributes: dict[str, Any] | None = None


class ApplyCouponRequest(BaseSchema):
    """Aplicação de cupom de desconto."""

    code: str = Field(min_length=1, max_length=40)

    @field_validator("code")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return value.strip().upper()


class ShippingQuoteRequest(BaseSchema):
    """Cotação de frete para um destino."""

    zipcode: str = Field(min_length=8, max_length=9)
    select_cheapest: bool = False


class ShippingOptionResponse(BaseSchema):
    """Opção de frete cotada."""

    method: str
    carrier: str
    name: str
    price: float
    delivery_days: int
    estimated_date: datetime | None = None
    is_estimate: bool = False


class SetPaymentRequest(BaseSchema):
    """Definição da forma de pagamento e geração da cobrança."""

    method: PaymentMethod
    card_token: str | None = Field(
        default=None, description="Token do cartão gerado no cliente (nunca o número)"
    )
    installments: int = Field(default=1, ge=1, le=24)


class PaymentResponse(BaseSchema):
    """Retorno da criação de uma cobrança."""

    success: bool
    external_id: str | None = None
    status: PaymentStatus
    method: PaymentMethod | None = None
    amount: float
    payment_url: str | None = None
    qr_code: str | None = None
    qr_code_base64: str | None = None
    barcode: str | None = None
    expires_at: datetime | None = None
    error: str | None = None


class OrderStatusResponse(BaseSchema):
    """Situação detalhada do pedido, com rastreio ao vivo."""

    order: dict[str, Any]
    status: str
    payment_status: str
    estimated_delivery: str | None = None
    tracking: dict[str, Any] | None = None


class TrackingUpdateRequest(BaseSchema):
    """Registro do código de rastreio de um pedido."""

    tracking_code: str = Field(min_length=5, max_length=64)
    tracking_url: str | None = None
    notify_customer: bool = True
