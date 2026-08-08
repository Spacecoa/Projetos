"""Modelo de cliente.

Dados sensíveis (CPF, e-mail) são persistidos criptografados com AES-256-GCM.
As propriedades ``cpf``/``email`` fazem cripto/decripto de forma transparente e
mantêm um hash HMAC para permitir busca sem expor o valor em claro.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.security import decrypt_value, encrypt_value, hash_identifier
from app.models.base import BaseModel, JSONBType, StringArray, UUIDType, utcnow

if TYPE_CHECKING:
    from app.models.conversation import Conversation
    from app.models.order import Order
    from app.models.store import Store


class Customer(BaseModel):
    """Cliente de uma loja, identificado pelo número de WhatsApp."""

    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("store_id", "phone", name="uq_customers_store_phone"),
        Index("ix_customers_store_last_contact", "store_id", "last_contact_at"),
        Index("ix_customers_cpf_hash", "cpf_hash"),
        {"comment": "Clientes atendidos, isolados por loja"},
    )

    store_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False, index=True
    )
    phone: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="E.164 sem '+', ex.: 5511999998888"
    )
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)

    # ------------------------------------------- dados sensíveis (cifrados)
    email_encrypted: Mapped[str | None] = mapped_column(String(500), nullable=True)
    cpf_encrypted: Mapped[str | None] = mapped_column(String(500), nullable=True)
    cpf_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="HMAC-SHA256 do CPF para busca sem decriptar"
    )

    address: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    preferences: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    history_summary: Mapped[dict[str, Any]] = mapped_column(
        JSONBType,
        nullable=False,
        default=lambda: {
            "total_orders": 0,
            "total_spent": 0.0,
            "favorite_categories": [],
            "last_products": [],
        },
    )
    tags: Mapped[list[str]] = mapped_column(StringArray, nullable=False, default=list)

    first_contact_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_contact_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    total_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_spent: Mapped[float] = mapped_column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )

    is_blocked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    block_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    opted_out: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="Cliente pediu para não receber mensagens ativas (LGPD)",
    )

    store: Mapped[Store] = relationship(back_populates="customers", lazy="raise")
    conversations: Mapped[list[Conversation]] = relationship(
        back_populates="customer", cascade="all, delete-orphan", lazy="raise"
    )
    orders: Mapped[list[Order]] = relationship(
        back_populates="customer", cascade="all, delete-orphan", lazy="raise"
    )

    # ------------------------------------------- propriedades transparentes
    @property
    def email(self) -> str | None:
        """E-mail em texto claro (descriptografado sob demanda)."""
        if not self.email_encrypted:
            return None
        try:
            return decrypt_value(self.email_encrypted)
        except ValueError:
            return None

    @email.setter
    def email(self, value: str | None) -> None:
        self.email_encrypted = encrypt_value(value.strip().lower()) if value else None

    @property
    def cpf(self) -> str | None:
        """CPF em texto claro (descriptografado sob demanda)."""
        if not self.cpf_encrypted:
            return None
        try:
            return decrypt_value(self.cpf_encrypted)
        except ValueError:
            return None

    @cpf.setter
    def cpf(self, value: str | None) -> None:
        if not value:
            self.cpf_encrypted = None
            self.cpf_hash = None
            return
        digits = "".join(ch for ch in value if ch.isdigit())
        self.cpf_encrypted = encrypt_value(digits)
        self.cpf_hash = hash_identifier(digits)

    @property
    def masked_cpf(self) -> str | None:
        """CPF mascarado no formato ``***.***.***-99`` para exibição."""
        cpf = self.cpf
        if not cpf or len(cpf) != 11:
            return None
        return f"***.***.***-{cpf[-2:]}"

    @property
    def display_name(self) -> str:
        """Primeiro nome do cliente ou um tratamento genérico."""
        if self.name:
            return self.name.split()[0].title()
        return "cliente"

    @property
    def is_returning(self) -> bool:
        """Indica se o cliente já comprou antes."""
        return self.total_orders > 0

    # ------------------------------------------------------------ métodos
    def touch(self) -> None:
        """Atualiza o último contato — chamado a cada mensagem recebida."""
        self.last_contact_at = utcnow()

    def register_purchase(self, amount: float, categories: list[str] | None = None) -> None:
        """Atualiza o resumo histórico após um pedido pago.

        Args:
            amount: Valor total do pedido.
            categories: Categorias dos itens comprados.
        """
        self.total_orders += 1
        self.total_spent = float(self.total_spent or 0) + float(amount)

        summary = dict(self.history_summary or {})
        summary["total_orders"] = self.total_orders
        summary["total_spent"] = float(self.total_spent)
        if categories:
            favorites: list[str] = list(summary.get("favorite_categories") or [])
            for category in categories:
                if category and category not in favorites:
                    favorites.append(category)
            summary["favorite_categories"] = favorites[:10]
        self.history_summary = summary

    def to_context(self) -> dict[str, Any]:
        """Representação do cliente para o contexto do LLM (sem PII sensível)."""
        return {
            "nome": self.name or "não informado",
            "primeiro_nome": self.display_name,
            "cliente_recorrente": self.is_returning,
            "total_pedidos": self.total_orders,
            "preferencias": self.preferences or {},
            "categorias_favoritas": (self.history_summary or {}).get("favorite_categories", []),
            "tem_endereco": bool(self.address),
            "tags": self.tags or [],
        }

    def to_dict(self, *, exclude: set[str] | None = None) -> dict[str, Any]:
        """Serialização segura: nunca expõe os campos cifrados brutos."""
        excluded = {"email_encrypted", "cpf_encrypted", "cpf_hash"} | (exclude or set())
        data = super().to_dict(exclude=excluded)
        data["email"] = self.email
        data["cpf"] = self.masked_cpf
        return data

    def to_lgpd_export(self) -> dict[str, Any]:
        """Exportação completa dos dados pessoais (direito de portabilidade)."""
        data = super().to_dict(exclude={"email_encrypted", "cpf_encrypted", "cpf_hash"})
        data["email"] = self.email
        data["cpf"] = self.cpf
        return data

    def anonymize(self) -> None:
        """Anonimiza o cadastro mantendo os agregados contábeis (LGPD).

        O registro não é removido porque pedidos emitidos precisam continuar
        existindo por obrigação fiscal; apenas os identificadores pessoais são
        apagados.
        """
        anonymous_id = str(self.id)[:8]
        self.name = f"Cliente anonimizado {anonymous_id}"
        self.phone = f"anon-{anonymous_id}"
        self.email_encrypted = None
        self.cpf_encrypted = None
        self.cpf_hash = None
        self.address = {}
        self.preferences = {}
        self.history_summary = {"anonymized": True}
        self.tags = ["anonimizado"]
        self.opted_out = True
        self.is_blocked = True
        self.block_reason = "Anonimizado a pedido do titular (LGPD)"
