"""Modelos SQLAlchemy.

Importar este pacote registra todos os modelos no ``Base.metadata``, o que é
requisito para o autogenerate do Alembic e para ``create_all`` nos testes.
"""

from app.models.analytics import AnalyticsEvent, Coupon, DailyMetric
from app.models.base import Base, BaseModel, TimestampMixin, UUIDMixin
from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.handoff import HandoffRequest, StockReservation
from app.models.message import Message
from app.models.order import Order
from app.models.product import Product
from app.models.store import Store, User

__all__ = [
    "AnalyticsEvent",
    "Base",
    "BaseModel",
    "Conversation",
    "Coupon",
    "Customer",
    "DailyMetric",
    "HandoffRequest",
    "Message",
    "Order",
    "Product",
    "StockReservation",
    "Store",
    "TimestampMixin",
    "UUIDMixin",
    "User",
]
