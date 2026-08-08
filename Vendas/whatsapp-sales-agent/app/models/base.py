"""Base declarativa do SQLAlchemy, mixins e tipos portáveis.

Os tipos exportados aqui (``JSONBType``, ``StringArray``, ``TSVectorType``)
usam a implementação nativa do PostgreSQL em produção e caem para variantes
compatíveis no SQLite, o que permite rodar a suíte unitária sem subir um banco.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import Enum as PyEnum
from typing import Any

from sqlalchemy import DateTime, Enum, MetaData, String, Text, Uuid, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column
from sqlalchemy.types import JSON

#: Convenção de nomes para índices/constraints — mantém as migrações do Alembic
#: determinísticas e reversíveis.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

#: JSONB no PostgreSQL, JSON no SQLite (testes).
JSONBType = JSONB().with_variant(JSON(), "sqlite")
#: ARRAY(TEXT) no PostgreSQL, JSON no SQLite.
StringArray = ARRAY(String()).with_variant(JSON(), "sqlite")
#: TSVECTOR no PostgreSQL, TEXT no SQLite.
TSVectorType = TSVECTOR().with_variant(Text(), "sqlite")
#: UUID nativo em ambos os dialetos suportados.
UUIDType = Uuid(as_uuid=True)


def utcnow() -> datetime:
    """Instante atual com timezone UTC explícito."""
    return datetime.now(UTC)


def enum_type(enum_cls: type[PyEnum], name: str) -> Enum:
    """Cria um tipo ENUM persistindo os *valores* (não os nomes) do enum Python.

    Sem ``values_callable`` o SQLAlchemy grava ``IN_STOCK`` em vez de
    ``in_stock``, divergindo do contrato exposto pela API.
    """
    return Enum(
        enum_cls,
        name=name,
        values_callable=lambda enum: [member.value for member in enum],
        native_enum=True,
        validate_strings=True,
    )


class Base(DeclarativeBase):
    """Base declarativa comum a todos os modelos."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    type_annotation_map = {
        dict[str, Any]: JSONBType,
        list[str]: StringArray,
        uuid.UUID: UUIDType,
    }

    @declared_attr.directive
    def __tablename__(cls) -> str:  # noqa: N805
        """Nome de tabela derivado do nome da classe em snake_case plural."""
        name = cls.__name__
        snake = "".join(f"_{ch.lower()}" if ch.isupper() else ch for ch in name).lstrip("_")
        if snake.endswith(("s", "x", "z")):
            return snake + "es"
        if snake.endswith("y") and not snake.endswith(("ay", "ey", "oy", "uy")):
            return snake[:-1] + "ies"
        return snake + "s"

    def to_dict(self, *, exclude: set[str] | None = None) -> dict[str, Any]:
        """Serializa as colunas do modelo em um dicionário.

        Args:
            exclude: Nomes de colunas a omitir (ex.: campos sensíveis).
        """
        excluded = exclude or set()
        return {
            column.name: getattr(self, column.name)
            for column in self.__table__.columns
            if column.name not in excluded
        }

    def __repr__(self) -> str:  # pragma: no cover - debug
        pk = getattr(self, "id", None)
        return f"<{type(self).__name__} id={pk}>"


class UUIDMixin:
    """Chave primária UUID gerada na aplicação."""

    id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, primary_key=True, default=uuid.uuid4, sort_order=-100
    )


class TimestampMixin:
    """Colunas ``created_at`` / ``updated_at`` mantidas pelo banco."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default=utcnow,
        nullable=False,
        index=True,
        sort_order=100,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
        sort_order=101,
    )


class SoftDeleteMixin:
    """Exclusão lógica — preserva histórico de pedidos e conversas."""

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, sort_order=102
    )

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def soft_delete(self) -> None:
        """Marca o registro como excluído sem removê-lo fisicamente."""
        self.deleted_at = utcnow()


class BaseModel(Base, UUIDMixin, TimestampMixin):
    """Modelo base concreto: UUID + timestamps."""

    __abstract__ = True
