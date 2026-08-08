"""Schemas de analytics e relatórios."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field, model_validator

from app.schemas.common import BaseSchema
from app.utils.constants import EventType


class PeriodParams(BaseSchema):
    """Período consultado nos relatórios."""

    start: datetime | None = None
    end: datetime | None = None

    @model_validator(mode="after")
    def _validate_period(self) -> PeriodParams:
        if self.start and self.end and self.start > self.end:
            raise ValueError("A data inicial não pode ser posterior à final")
        return self


class FunnelStep(BaseSchema):
    """Uma etapa do funil de conversão."""

    step: str
    count: int
    conversion_from_previous: float
    conversion_from_top: float
    drop_off: int


class FunnelResponse(BaseSchema):
    """Funil de conversão completo."""

    period: dict[str, str]
    steps: list[FunnelStep]
    total_conversations: int
    total_orders: int
    overall_conversion_rate: float


class TopProduct(BaseSchema):
    """Produto no ranking de vendas."""

    product_id: str | None = None
    name: str | None = None
    sku: str | None = None
    quantity: int
    revenue: float


class SalesReportResponse(BaseSchema):
    """Relatório de vendas do período."""

    period: dict[str, str]
    orders: int
    revenue: float
    average_ticket: float
    by_status: dict[str, Any]
    by_payment_method: dict[str, int]
    top_products: list[TopProduct]


class PerformanceResponse(BaseSchema):
    """Métricas de performance do agente."""

    period: dict[str, str]
    avg_response_time_ms: int
    max_response_time_ms: int
    llm_responses: int
    total_conversations: int
    handoffs: int
    handoff_rate: float
    resolution_rate: float
    conversion_rate: float
    avg_satisfaction: float
    avg_messages_per_conversation: float
    errors: int


class SegmentEntry(BaseSchema):
    """Cliente dentro de um segmento RFM."""

    customer_id: str
    name: str | None = None
    phone: str
    orders: int
    total_spent: float
    days_since_contact: int
    rfm: str


class SegmentsResponse(BaseSchema):
    """Segmentação RFM da base de clientes."""

    reference_date: str
    segments: dict[str, Any]
    total_customers: int


class DashboardResponse(BaseSchema):
    """Indicadores da tela inicial do painel."""

    today: dict[str, Any]
    yesterday: dict[str, Any]
    trends: dict[str, float]
    pending_handoffs: int


class EventCreate(BaseSchema):
    """Registro manual de um evento analítico."""

    event_type: EventType
    conversation_id: uuid.UUID | None = None
    customer_id: uuid.UUID | None = None
    order_id: uuid.UUID | None = None
    product_id: uuid.UUID | None = None
    value: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
