"""Modelo da loja (tenant) e dos usuários do painel administrativo."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, time
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel, JSONBType, UUIDType, enum_type
from app.utils.constants import RetailType, ToneOfVoice, UserRole

if TYPE_CHECKING:
    from app.models.conversation import Conversation
    from app.models.customer import Customer
    from app.models.order import Order
    from app.models.product import Product

#: Configuração default de horário de funcionamento (seg-sex 9h-18h, sáb 9h-13h).
DEFAULT_BUSINESS_HOURS: dict[str, Any] = {
    "monday": {"open": "09:00", "close": "18:00"},
    "tuesday": {"open": "09:00", "close": "18:00"},
    "wednesday": {"open": "09:00", "close": "18:00"},
    "thursday": {"open": "09:00", "close": "18:00"},
    "friday": {"open": "09:00", "close": "18:00"},
    "saturday": {"open": "09:00", "close": "13:00"},
    "sunday": None,
}

_WEEKDAY_NAMES = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


class Store(BaseModel):
    """Loja atendida pelo agente — raiz do isolamento multi-tenant.

    Todos os demais modelos referenciam ``store_id``; nenhuma consulta de
    serviço deve ser executada sem esse filtro.
    """

    __tablename__ = "stores"
    __table_args__ = (
        Index("ix_stores_slug_active", "slug", "is_active"),
        {"comment": "Configuração de cada loja (tenant) atendida pelo agente"},
    )

    # ------------------------------------------------------------ identidade
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    agent_name: Mapped[str] = mapped_column(
        String(80), nullable=False, default="Sofia", server_default="Sofia"
    )
    retail_type: Mapped[RetailType] = mapped_column(
        enum_type(RetailType, "retail_type"), nullable=False, default=RetailType.GENERAL
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    logo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # -------------------------------------------------- posicionamento e voz
    target_audience: Mapped[str] = mapped_column(
        String(500), nullable=False, default="público geral", server_default="público geral"
    )
    tone_of_voice: Mapped[ToneOfVoice] = mapped_column(
        enum_type(ToneOfVoice, "tone_of_voice"), nullable=False, default=ToneOfVoice.FRIENDLY
    )
    differentiator: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
        default="atendimento rápido",
        server_default="atendimento rápido",
    )
    exchange_policy: Mapped[str] = mapped_column(
        Text, nullable=False, default="Trocas em até 7 dias corridos com nota fiscal."
    )

    # --------------------------------------------------- regras operacionais
    payment_methods: Mapped[dict[str, Any]] = mapped_column(
        JSONBType,
        nullable=False,
        default=lambda: {"pix": True, "credit_card": True, "boleto": True},
    )
    shipping_rules: Mapped[dict[str, Any]] = mapped_column(
        JSONBType,
        nullable=False,
        default=lambda: {
            "free_shipping_threshold": 299.0,
            "default_days": 5,
            "origin_zipcode": "01310100",
            "methods": ["pac", "sedex"],
        },
    )
    business_hours: Mapped[dict[str, Any]] = mapped_column(
        JSONBType, nullable=False, default=lambda: dict(DEFAULT_BUSINESS_HOURS)
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="America/Sao_Paulo", server_default="America/Sao_Paulo"
    )
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="BRL", server_default="BRL"
    )

    # ------------------------------------------------------------- contatos
    phone_numbers: Mapped[list[str]] = mapped_column(JSONBType, nullable=False, default=list)
    whatsapp_number: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    support_email: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # ---------------------------------------------------- comportamento bot
    max_bot_messages_before_human: Mapped[int] = mapped_column(
        Integer, nullable=False, default=25, server_default="25"
    )
    welcome_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    away_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    custom_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ------------------------------------------------- integrações da loja
    integration_config: Mapped[dict[str, Any]] = mapped_column(
        JSONBType, nullable=False, default=dict
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    # ----------------------------------------------------------- relações
    products: Mapped[list[Product]] = relationship(
        back_populates="store", cascade="all, delete-orphan", lazy="raise"
    )
    customers: Mapped[list[Customer]] = relationship(
        back_populates="store", cascade="all, delete-orphan", lazy="raise"
    )
    conversations: Mapped[list[Conversation]] = relationship(
        back_populates="store", cascade="all, delete-orphan", lazy="raise"
    )
    orders: Mapped[list[Order]] = relationship(
        back_populates="store", cascade="all, delete-orphan", lazy="raise"
    )
    users: Mapped[list[User]] = relationship(
        back_populates="store", cascade="all, delete-orphan", lazy="raise"
    )

    # ------------------------------------------------------------- métodos
    def is_open_at(self, moment: datetime | None = None) -> bool:
        """Informa se a loja está aberta no instante indicado.

        Args:
            moment: Instante a avaliar; usa o horário atual em UTC se omitido.

        Returns:
            ``True`` se houver expediente configurado cobrindo o horário.
        """
        moment = moment or datetime.now(UTC)
        local = self._to_local(moment)
        window = (self.business_hours or {}).get(_WEEKDAY_NAMES[local.weekday()])
        if not window:
            return False
        try:
            opens = time.fromisoformat(window["open"])
            closes = time.fromisoformat(window["close"])
        except (KeyError, ValueError, TypeError):
            return False
        return opens <= local.time() <= closes

    def next_opening(self, moment: datetime | None = None) -> str:
        """Descreve em português quando a loja reabre.

        Returns:
            Texto pronto para a mensagem de fora de expediente.
        """
        moment = moment or datetime.now(UTC)
        local = self._to_local(moment)
        labels = {
            "monday": "segunda-feira",
            "tuesday": "terça-feira",
            "wednesday": "quarta-feira",
            "thursday": "quinta-feira",
            "friday": "sexta-feira",
            "saturday": "sábado",
            "sunday": "domingo",
        }
        hours = self.business_hours or {}
        for offset in range(8):
            day_key = _WEEKDAY_NAMES[(local.weekday() + offset) % 7]
            window = hours.get(day_key)
            if not window or "open" not in window:
                continue
            if offset == 0 and local.time() < time.fromisoformat(window["open"]):
                return f"hoje às {window['open']}"
            if offset == 1:
                return f"amanhã às {window['open']}"
            if offset > 0:
                return f"{labels[day_key]} às {window['open']}"
        return "no próximo expediente"

    def _to_local(self, moment: datetime) -> datetime:
        """Converte um instante para o fuso configurado na loja."""
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        try:
            return moment.astimezone(ZoneInfo(self.timezone))
        except (ZoneInfoNotFoundError, ValueError):
            return moment.astimezone(UTC)

    @property
    def enabled_payment_methods(self) -> list[str]:
        """Métodos de pagamento habilitados, na ordem de exibição."""
        return [method for method, enabled in (self.payment_methods or {}).items() if enabled]

    @property
    def free_shipping_threshold(self) -> float | None:
        """Valor mínimo para frete grátis, se configurado."""
        value = (self.shipping_rules or {}).get("free_shipping_threshold")
        return float(value) if value is not None else None


class User(BaseModel):
    """Usuário do painel administrativo (RBAC por loja)."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("store_id", "email", name="uq_users_store_email"),
        Index("ix_users_store_role", "store_id", "role"),
        {"comment": "Operadores do painel administrativo"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        enum_type(UserRole, "user_role"), nullable=False, default=UserRole.ATTENDANT
    )
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    is_available: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
        comment="Disponível para receber atendimentos da fila de handoff",
    )

    store: Mapped[Store] = relationship(back_populates="users", lazy="joined")

    def to_dict(self, *, exclude: set[str] | None = None) -> dict[str, Any]:
        """Serializa o usuário, sempre omitindo o hash da senha."""
        excluded = {"hashed_password"} | (exclude or set())
        return super().to_dict(exclude=excluded)
