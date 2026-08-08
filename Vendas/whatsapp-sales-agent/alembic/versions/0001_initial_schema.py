"""Schema inicial completo

Revision ID: 0001_initial
Revises:
Create Date: 2026-01-15 10:00:00.000000

Esta migração de baseline cria o schema a partir dos metadados declarativos.
A opção é deliberada: o schema inicial tem 12 tabelas e 11 tipos ENUM, e
duplicar isso à mão só abriria espaço para divergência silenciosa entre modelo
e banco. As migrações seguintes são incrementais e autogeradas normalmente
(`alembic revision --autogenerate`), comparando contra este baseline.

Além das tabelas, aqui ficam os objetos específicos do PostgreSQL que o
autogenerate não cobre: extensões, o gatilho que mantém o `search_vector` dos
produtos e o índice GIN da busca full-text.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.models import Base

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: Função que alimenta o vetor de busca. Os pesos priorizam o nome (A) sobre
#: marca/categoria (B) e descrição (C) — buscar "camiseta" deve trazer antes o
#: produto chamado camiseta do que um que apenas a cita na descrição.
SEARCH_VECTOR_FUNCTION = """
CREATE OR REPLACE FUNCTION products_search_vector_update() RETURNS trigger AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('portuguese', coalesce(NEW.name, '')), 'A') ||
        setweight(to_tsvector('portuguese', coalesce(NEW.brand, '')), 'B') ||
        setweight(to_tsvector('portuguese', coalesce(NEW.category, '')), 'B') ||
        setweight(to_tsvector('portuguese', coalesce(NEW.subcategory, '')), 'B') ||
        setweight(to_tsvector('portuguese', coalesce(NEW.sku, '')), 'B') ||
        setweight(to_tsvector('portuguese', coalesce(NEW.short_description, '')), 'C') ||
        setweight(to_tsvector('portuguese', coalesce(NEW.description, '')), 'D') ||
        setweight(
            to_tsvector('portuguese', coalesce(array_to_string(NEW.tags, ' '), '')), 'B'
        );
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
"""

SEARCH_VECTOR_TRIGGER = """
CREATE TRIGGER products_search_vector_trigger
BEFORE INSERT OR UPDATE OF name, brand, category, subcategory, sku,
                          short_description, description, tags
ON products
FOR EACH ROW EXECUTE FUNCTION products_search_vector_update();
"""


def upgrade() -> None:
    """Cria o schema completo e os objetos específicos do PostgreSQL."""
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if is_postgres:
        # unaccent permite buscar "tenis" e encontrar "tênis".
        op.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    Base.metadata.create_all(bind=bind)

    if is_postgres:
        op.execute(SEARCH_VECTOR_FUNCTION)
        op.execute(SEARCH_VECTOR_TRIGGER)
        # Popula o vetor das linhas já existentes (no-op em base nova).
        op.execute("UPDATE products SET updated_at = updated_at")

        # Índice parcial: a fila de handoff só consulta itens não resolvidos.
        op.execute(
            """
            CREATE INDEX IF NOT EXISTS ix_handoff_pending
            ON handoff_requests (store_id, priority, created_at)
            WHERE status IN ('queued', 'assigned')
            """
        )
        # Índice parcial das reservas ativas, varridas a cada 5 minutos.
        op.execute(
            """
            CREATE INDEX IF NOT EXISTS ix_reservations_active
            ON stock_reservations (expires_at)
            WHERE released_at IS NULL
            """
        )
        # Busca por similaridade no nome do produto (fallback do full-text).
        op.execute(
            """
            CREATE INDEX IF NOT EXISTS ix_products_name_trgm
            ON products USING gin (name gin_trgm_ops)
            """
        )


def downgrade() -> None:
    """Remove o schema completo."""
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if is_postgres:
        op.execute("DROP INDEX IF EXISTS ix_products_name_trgm")
        op.execute("DROP INDEX IF EXISTS ix_reservations_active")
        op.execute("DROP INDEX IF EXISTS ix_handoff_pending")
        op.execute("DROP TRIGGER IF EXISTS products_search_vector_trigger ON products")
        op.execute("DROP FUNCTION IF EXISTS products_search_vector_update()")

    Base.metadata.drop_all(bind=bind)

    if is_postgres:
        # Os tipos ENUM não são removidos pelo drop_all quando criados via
        # metadata compartilhada entre tabelas.
        for enum_name in (
            "retail_type",
            "tone_of_voice",
            "user_role",
            "stock_status",
            "conversation_status",
            "conversation_state",
            "message_direction",
            "message_type",
            "message_intent",
            "order_status",
            "payment_method",
            "payment_status",
            "shipping_method",
            "handoff_reason",
            "handoff_priority",
            "handoff_status",
            "analytics_event_type",
        ):
            op.execute(sa.text(f"DROP TYPE IF EXISTS {enum_name}"))
