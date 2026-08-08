"""Schemas de loja e usuários administrativos."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import EmailStr, Field, field_validator

from app.schemas.common import BaseSchema, TimestampedSchema
from app.utils.constants import RetailType, ToneOfVoice, UserRole
from app.utils.helpers import slugify
from app.utils.validators import normalize_phone


class StoreBase(BaseSchema):
    """Campos configuráveis de uma loja."""

    name: str = Field(min_length=2, max_length=200)
    agent_name: str = Field(default="Sofia", max_length=80)
    retail_type: RetailType = RetailType.GENERAL
    description: str | None = None
    logo_url: str | None = Field(default=None, max_length=500)

    target_audience: str = Field(default="público geral", max_length=500)
    tone_of_voice: ToneOfVoice = ToneOfVoice.FRIENDLY
    differentiator: str = Field(default="atendimento rápido", max_length=500)
    exchange_policy: str = Field(default="Trocas em até 7 dias corridos com nota fiscal.")

    payment_methods: dict[str, Any] = Field(
        default_factory=lambda: {"pix": True, "credit_card": True, "boleto": True}
    )
    shipping_rules: dict[str, Any] = Field(default_factory=dict)
    business_hours: dict[str, Any] = Field(default_factory=dict)
    timezone: str = "America/Sao_Paulo"
    currency: str = Field(default="BRL", min_length=3, max_length=3)

    phone_numbers: list[str] = Field(default_factory=list)
    whatsapp_number: str | None = None
    support_email: EmailStr | None = None

    max_bot_messages_before_human: int = Field(default=25, ge=1, le=200)
    welcome_message: str | None = None
    away_message: str | None = None
    custom_instructions: str | None = Field(default=None, max_length=4000)

    @field_validator("whatsapp_number")
    @classmethod
    def _normalize_whatsapp(cls, value: str | None) -> str | None:
        if not value:
            return None
        normalized = normalize_phone(value)
        if not normalized:
            raise ValueError("Número de WhatsApp inválido")
        return normalized

    @field_validator("phone_numbers")
    @classmethod
    def _normalize_phones(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for phone in value:
            clean = normalize_phone(phone)
            if clean is None:
                raise ValueError(f"Telefone inválido: {phone}")
            normalized.append(clean)
        return normalized


class StoreCreate(StoreBase):
    """Dados para cadastrar uma loja."""

    slug: str | None = Field(default=None, max_length=120)

    @field_validator("slug")
    @classmethod
    def _normalize_slug(cls, value: str | None) -> str | None:
        return slugify(value) if value else None

    def resolved_slug(self) -> str:
        """Slug informado ou derivado do nome da loja."""
        return self.slug or slugify(self.name)


class StoreUpdate(BaseSchema):
    """Atualização parcial da configuração da loja."""

    name: str | None = Field(default=None, min_length=2, max_length=200)
    agent_name: str | None = Field(default=None, max_length=80)
    retail_type: RetailType | None = None
    description: str | None = None
    logo_url: str | None = None
    target_audience: str | None = Field(default=None, max_length=500)
    tone_of_voice: ToneOfVoice | None = None
    differentiator: str | None = Field(default=None, max_length=500)
    exchange_policy: str | None = None
    payment_methods: dict[str, Any] | None = None
    shipping_rules: dict[str, Any] | None = None
    business_hours: dict[str, Any] | None = None
    timezone: str | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    phone_numbers: list[str] | None = None
    whatsapp_number: str | None = None
    support_email: EmailStr | None = None
    max_bot_messages_before_human: int | None = Field(default=None, ge=1, le=200)
    welcome_message: str | None = None
    away_message: str | None = None
    custom_instructions: str | None = Field(default=None, max_length=4000)
    is_active: bool | None = None


class StoreResponse(StoreBase, TimestampedSchema):
    """Loja retornada pela API."""

    slug: str
    is_active: bool
    is_open: bool = Field(default=True, description="Se está em horário de atendimento")


# ---------------------------------------------------------------------------
# Usuários / autenticação
# ---------------------------------------------------------------------------


class UserBase(BaseSchema):
    """Campos comuns de um usuário do painel."""

    email: EmailStr
    full_name: str = Field(min_length=2, max_length=200)
    role: UserRole = UserRole.ATTENDANT
    phone: str | None = None
    is_active: bool = True
    is_available: bool = True

    @field_validator("phone")
    @classmethod
    def _normalize_phone(cls, value: str | None) -> str | None:
        if not value:
            return None
        return normalize_phone(value) or value


class UserCreate(UserBase):
    """Criação de usuário administrativo."""

    password: str = Field(min_length=8, max_length=128)
    store_id: uuid.UUID | None = None

    @field_validator("password")
    @classmethod
    def _validate_strength(cls, value: str) -> str:
        if value.isdigit() or value.isalpha():
            raise ValueError("A senha deve combinar letras e números")
        return value


class UserUpdate(BaseSchema):
    """Atualização parcial de usuário."""

    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    role: UserRole | None = None
    phone: str | None = None
    is_active: bool | None = None
    is_available: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)


class UserResponse(UserBase, TimestampedSchema):
    """Usuário retornado pela API (nunca inclui a senha)."""

    store_id: uuid.UUID


class LoginRequest(BaseSchema):
    """Credenciais de acesso ao painel."""

    email: EmailStr
    password: str = Field(min_length=1)
    store_slug: str | None = Field(
        default=None, description="Obrigatório quando o e-mail existe em várias lojas"
    )


class TokenResponse(BaseSchema):
    """Par de tokens emitido no login."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserResponse


class RefreshRequest(BaseSchema):
    """Renovação de token de acesso."""

    refresh_token: str
