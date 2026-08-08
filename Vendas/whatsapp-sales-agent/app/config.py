"""Configuração da aplicação via Pydantic Settings.

Todas as variáveis são lidas do ambiente (ou de um arquivo ``.env``) e
validadas na inicialização. Falhas de validação abortam o boot — é preferível
não subir a quebrar em produção por credencial ausente.
"""

from __future__ import annotations

import base64
from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configurações da aplicação carregadas do ambiente."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---------------------------------------------------------------- app
    app_name: str = "WhatsApp Sales Agent"
    app_version: str = "1.0.0"
    environment: Literal["development", "staging", "production", "test"] = "development"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    api_v1_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    force_https: bool = False

    # ----------------------------------------------------------- segurança
    secret_key: str = Field(min_length=32)
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=60, ge=1, le=1440)
    refresh_token_expire_minutes: int = Field(default=10080, ge=60)
    encryption_key: str | None = None

    rate_limit_per_ip: int = Field(default=20, ge=1)
    rate_limit_per_phone: int = Field(default=20, ge=1)
    whatsapp_send_rate_limit: int = Field(default=20, ge=1)

    # ------------------------------------------------------------- storage
    database_url: str = "postgresql+asyncpg://sales:sales@localhost:5432/sales_agent"
    database_pool_size: int = Field(default=10, ge=1)
    database_max_overflow: int = Field(default=20, ge=0)
    database_echo: bool = False

    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"

    # ----------------------------------------------------------------- llm
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_fallback_model: str = "gpt-3.5-turbo"
    openai_timeout_seconds: float = Field(default=30.0, gt=0)
    llm_max_tokens: int = Field(default=800, ge=64, le=8192)
    llm_temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    llm_max_retries: int = Field(default=3, ge=1, le=10)
    llm_cache_ttl_seconds: int = Field(default=300, ge=0)
    llm_circuit_breaker_threshold: int = Field(default=5, ge=1)
    llm_circuit_breaker_timeout: int = Field(default=60, ge=1)

    # ------------------------------------------------------------ whatsapp
    whatsapp_api_type: Literal["evolution", "twilio"] = "evolution"
    evolution_api_url: str = "http://localhost:8080"
    evolution_api_key: str = ""
    evolution_instance: str = "sales-agent"
    whatsapp_webhook_secret: str = ""

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_whatsapp_number: str = ""

    # ----------------------------------------------------------- pagamento
    payment_provider: Literal["mercadopago"] = "mercadopago"
    mercadopago_access_token: str = ""
    mercadopago_webhook_secret: str = ""
    mercadopago_api_url: str = "https://api.mercadopago.com"
    payment_pix_expiration_minutes: int = Field(default=30, ge=5)
    payment_boleto_expiration_days: int = Field(default=3, ge=1)

    # --------------------------------------------------------------- frete
    shipping_provider: Literal["melhor_envio", "correios"] = "melhor_envio"
    melhor_envio_token: str = ""
    melhor_envio_api_url: str = "https://melhorenvio.com.br"
    correios_usuario: str = ""
    correios_senha: str = ""
    correios_api_url: str = "https://api.correios.com.br"
    shipping_origin_zipcode: str = "01310100"
    free_shipping_threshold: Decimal = Decimal("299.00")

    # ------------------------------------------------------- notificações
    admin_notification_email: str = ""
    admin_notification_whatsapp: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "no-reply@example.com"

    sentry_dsn: str = ""
    prometheus_enabled: bool = True

    # ------------------------------------------------------------- negócio
    stock_reservation_minutes: int = Field(default=30, ge=1)
    cart_abandonment_hours: int = Field(default=24, ge=1)
    payment_reminder_minutes: int = Field(default=15, ge=1)
    review_request_days: int = Field(default=7, ge=1)
    state_timeout_minutes: int = Field(default=15, ge=1)
    max_bot_messages_before_human: int = Field(default=25, ge=1)
    max_understanding_failures: int = Field(default=3, ge=1)

    # ------------------------------------------------------------ validação
    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: Any) -> Any:
        """Aceita lista JSON ou string separada por vírgulas."""
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                return value
            return [item.strip() for item in stripped.split(",") if item.strip()]
        return value

    @field_validator("secret_key", "jwt_secret")
    @classmethod
    def _reject_placeholder_secrets(cls, value: str, info: ValidationInfo) -> str:
        """Impede que os placeholders do ``.env.example`` cheguem à produção."""
        if value.lower().startswith("troque"):
            raise ValueError(
                f"{info.field_name} ainda contém o valor de exemplo. "
                'Gere um segredo com: python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        return value

    @field_validator("encryption_key")
    @classmethod
    def _validate_encryption_key(cls, value: str | None) -> str | None:
        """A chave AES precisa ter exatamente 32 bytes (256 bits) em base64."""
        if not value:
            return None
        try:
            raw = base64.b64decode(value, validate=True)
        except Exception as exc:  # noqa: BLE001 - erro de configuração
            raise ValueError("ENCRYPTION_KEY deve estar em base64 válido") from exc
        if len(raw) != 32:
            raise ValueError(
                f"ENCRYPTION_KEY deve ter 32 bytes decodificados (AES-256), obtido {len(raw)}"
            )
        return value

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        if not value.startswith(("postgresql+asyncpg://", "sqlite+aiosqlite://")):
            raise ValueError("DATABASE_URL deve usar o driver assíncrono 'postgresql+asyncpg://'")
        return value

    @model_validator(mode="after")
    def _validate_production_requirements(self) -> Settings:
        """Em produção, credenciais externas e HTTPS deixam de ser opcionais."""
        if self.environment != "production":
            return self

        missing: list[str] = []
        if not self.openai_api_key:
            missing.append("OPENAI_API_KEY")
        if not self.encryption_key:
            missing.append("ENCRYPTION_KEY")
        if self.whatsapp_api_type == "evolution":
            if not self.evolution_api_key:
                missing.append("EVOLUTION_API_KEY")
        elif not (self.twilio_account_sid and self.twilio_auth_token):
            missing.append("TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN")
        if not self.mercadopago_access_token:
            missing.append("MERCADOPAGO_ACCESS_TOKEN")
        if not self.whatsapp_webhook_secret:
            missing.append("WHATSAPP_WEBHOOK_SECRET")

        if missing:
            raise ValueError(
                "Variáveis obrigatórias em produção não configuradas: " + ", ".join(missing)
            )
        if self.debug:
            raise ValueError("DEBUG não pode estar habilitado em produção")
        return self

    # ------------------------------------------------------- propriedades
    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def is_testing(self) -> bool:
        return self.environment == "test"

    @property
    def encryption_key_bytes(self) -> bytes:
        """Chave AES-256 em bytes; deriva do ``secret_key`` se não configurada.

        A derivação é um fallback para ambientes de desenvolvimento — em
        produção ``ENCRYPTION_KEY`` é obrigatória (ver validador acima).
        """
        if self.encryption_key:
            return base64.b64decode(self.encryption_key)
        import hashlib

        return hashlib.sha256(self.secret_key.encode("utf-8")).digest()

    @property
    def sync_database_url(self) -> str:
        """URL síncrona equivalente, usada pelo Alembic."""
        return self.database_url.replace("+asyncpg", "").replace("+aiosqlite", "")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Retorna a instância singleton de :class:`Settings`."""
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
