"""Schemas de cliente."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import EmailStr, Field, field_validator

from app.schemas.common import AddressSchema, BaseSchema, TimestampedSchema
from app.utils.validators import normalize_cpf, normalize_phone


class CustomerBase(BaseSchema):
    """Campos editáveis de um cliente."""

    name: str | None = Field(default=None, max_length=200)
    email: EmailStr | None = None
    cpf: str | None = None
    address: dict[str, Any] = Field(default_factory=dict)
    preferences: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)

    @field_validator("cpf")
    @classmethod
    def _validate_cpf(cls, value: str | None) -> str | None:
        if not value:
            return None
        normalized = normalize_cpf(value)
        if not normalized:
            raise ValueError("CPF inválido")
        return normalized


class CustomerCreate(CustomerBase):
    """Cadastro manual de cliente pelo painel."""

    phone: str

    @field_validator("phone")
    @classmethod
    def _normalize_phone(cls, value: str) -> str:
        normalized = normalize_phone(value)
        if not normalized:
            raise ValueError("Telefone inválido")
        return normalized


class CustomerUpdate(CustomerBase):
    """Atualização parcial de cliente."""

    is_blocked: bool | None = None
    block_reason: str | None = Field(default=None, max_length=500)
    opted_out: bool | None = None


class CustomerResponse(TimestampedSchema):
    """Cliente retornado pela API — o CPF sai sempre mascarado."""

    store_id: uuid.UUID
    phone: str
    name: str | None = None
    email: str | None = None
    cpf: str | None = Field(default=None, description="Mascarado: ***.***.***-99")
    address: dict[str, Any] = Field(default_factory=dict)
    preferences: dict[str, Any] = Field(default_factory=dict)
    history_summary: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    first_contact_at: datetime
    last_contact_at: datetime
    total_orders: int = 0
    total_spent: float = 0.0
    is_blocked: bool = False
    opted_out: bool = False

    @classmethod
    def from_model(cls, customer: Any) -> CustomerResponse:
        """Constrói a resposta usando o CPF mascarado do modelo."""
        data = customer.to_dict()
        data["cpf"] = customer.masked_cpf
        data["email"] = customer.email
        return cls.model_validate(data)


class CustomerAddressUpdate(BaseSchema):
    """Atualização do endereço de entrega do cliente."""

    address: AddressSchema


class LGPDExportResponse(BaseSchema):
    """Exportação completa dos dados pessoais (LGPD, art. 18)."""

    customer: dict[str, Any]
    conversations: list[dict[str, Any]]
    messages: list[dict[str, Any]]
    orders: list[dict[str, Any]]
    exported_at: datetime


class LGPDDeleteRequest(BaseSchema):
    """Pedido de exclusão/anonimização de dados pessoais."""

    confirm: bool = Field(description="Confirmação explícita do titular")
    reason: str | None = Field(default=None, max_length=500)
