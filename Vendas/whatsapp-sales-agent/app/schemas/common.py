"""Schemas comuns: paginação, respostas padrão e tipos reutilizáveis."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.utils.constants import BR_STATES
from app.utils.validators import normalize_cep, normalize_phone, validate_cep

T = TypeVar("T")


class BaseSchema(BaseModel):
    """Base dos schemas com suporte a objetos ORM."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="ignore")


class TimestampedSchema(BaseSchema):
    """Campos de auditoria presentes em todas as entidades."""

    id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class PaginationParams(BaseSchema):
    """Parâmetros de paginação das listagens."""

    page: int = Field(default=1, ge=1, description="Página (base 1)")
    page_size: int = Field(default=20, ge=1, le=100, description="Itens por página")

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        return self.page_size


class PaginatedResponse(BaseSchema, Generic[T]):
    """Envelope padrão das respostas paginadas."""

    items: list[T]
    total: int
    page: int
    page_size: int
    pages: int

    @classmethod
    def create(
        cls, items: list[T], *, total: int, page: int, page_size: int
    ) -> PaginatedResponse[T]:
        """Monta a resposta calculando o número de páginas."""
        return cls(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            pages=max(1, (total + page_size - 1) // page_size),
        )


class MessageResponse(BaseSchema):
    """Resposta simples de sucesso."""

    success: bool = True
    message: str


class ErrorResponse(BaseSchema):
    """Corpo padrão de erro da API."""

    error: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class AddressSchema(BaseSchema):
    """Endereço brasileiro validado."""

    zipcode: str = Field(description="CEP com ou sem máscara")
    street: str = Field(min_length=2, max_length=200)
    number: str = Field(default="s/n", max_length=20)
    complement: str | None = Field(default=None, max_length=100)
    district: str | None = Field(default=None, max_length=100)
    city: str = Field(min_length=2, max_length=100)
    state: str = Field(min_length=2, max_length=2)
    reference: str | None = Field(default=None, max_length=200)

    @field_validator("zipcode")
    @classmethod
    def _validate_zipcode(cls, value: str) -> str:
        normalized = normalize_cep(value)
        if not normalized:
            raise ValueError("CEP inválido")
        return normalized

    @field_validator("state")
    @classmethod
    def _validate_state(cls, value: str) -> str:
        uf = value.strip().upper()
        if uf not in BR_STATES:
            raise ValueError(f"UF inválida: {uf}")
        return uf


class PhoneNumber(BaseSchema):
    """Telefone normalizado para o formato E.164 sem ``+``."""

    phone: str

    @field_validator("phone")
    @classmethod
    def _normalize(cls, value: str) -> str:
        normalized = normalize_phone(value)
        if not normalized:
            raise ValueError("Telefone inválido")
        return normalized


class HealthStatus(BaseSchema):
    """Resposta dos endpoints de health check."""

    status: str
    service: str
    version: str
    environment: str
    checks: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime


def validate_zipcode_value(value: str) -> str:
    """Valida um CEP em campos avulsos de schema."""
    if not validate_cep(value):
        raise ValueError("CEP inválido")
    return normalize_cep(value) or value
