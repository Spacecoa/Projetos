"""Serviço de catálogo: busca, recomendação e controle de estoque.

A busca usa full-text do PostgreSQL (``tsvector`` + ``ts_rank``) quando o
dialeto suporta, e cai para ``ILIKE`` no SQLite usado pelos testes.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.exceptions import NotFoundError, OutOfStockError
from app.core.logging import logger
from app.models.customer import Customer
from app.models.handoff import StockReservation
from app.models.product import Product
from app.utils.constants import MAX_RELATED_PRODUCTS, RelationType, StockStatus
from app.utils.helpers import parse_uuid


class CatalogService:
    """Consultas e operações sobre o catálogo de uma loja.

    Todas as consultas são filtradas por ``store_id`` — o isolamento
    multi-tenant é responsabilidade desta camada, não do chamador.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @property
    def _is_postgres(self) -> bool:
        return self.session.bind is not None and self.session.bind.dialect.name == "postgresql"

    # ---------------------------------------------------------------- busca
    def _base_query(self, store_id: uuid.UUID) -> Select[tuple[Product]]:
        """Consulta base com os filtros obrigatórios de tenant e disponibilidade."""
        return select(Product).where(
            Product.store_id == store_id,
            Product.is_active.is_(True),
            Product.deleted_at.is_(None),
        )

    async def search_products(
        self,
        store_id: uuid.UUID,
        *,
        query: str | None = None,
        category: str | None = None,
        subcategory: str | None = None,
        attributes: dict[str, Any] | None = None,
        min_price: Decimal | float | None = None,
        max_price: Decimal | float | None = None,
        tags: list[str] | None = None,
        in_stock_only: bool = True,
        limit: int = 10,
        offset: int = 0,
    ) -> list[Product]:
        """Busca produtos combinando texto livre e filtros estruturados.

        Args:
            store_id: Loja (obrigatório).
            query: Texto livre buscado em nome, descrição, tags e marca.
            category: Filtro exato de categoria (case-insensitive).
            subcategory: Filtro exato de subcategoria.
            attributes: Variações desejadas (ex.: ``{"cor": "preto"}``).
            min_price: Preço mínimo.
            max_price: Preço máximo.
            tags: Produto deve conter ao menos uma destas tags.
            in_stock_only: Exclui itens esgotados (mantém pré-venda).
            limit: Máximo de resultados.
            offset: Deslocamento para paginação.

        Returns:
            Produtos ordenados por relevância (ou por vendas, sem texto).
        """
        statement = self._base_query(store_id)

        if category:
            statement = statement.where(func.lower(Product.category) == category.strip().lower())
        if subcategory:
            statement = statement.where(
                func.lower(Product.subcategory) == subcategory.strip().lower()
            )
        if min_price is not None:
            statement = statement.where(Product.sale_price >= Decimal(str(min_price)))
        if max_price is not None:
            statement = statement.where(Product.sale_price <= Decimal(str(max_price)))
        if in_stock_only:
            statement = statement.where(
                or_(
                    Product.stock_quantity > Product.reserved_quantity,
                    Product.stock_status == StockStatus.PRE_ORDER,
                )
            )
        if tags:
            statement = self._apply_tag_filter(statement, tags)

        cleaned_query = (query or "").strip()
        if cleaned_query:
            statement, ranked = self._apply_text_search(statement, cleaned_query)
            if not ranked:
                statement = statement.order_by(
                    Product.is_bestseller.desc(), Product.sales_count.desc()
                )
        else:
            statement = statement.order_by(
                Product.is_featured.desc(),
                Product.is_bestseller.desc(),
                Product.sales_count.desc(),
                Product.created_at.desc(),
            )

        # Os atributos são filtrados em memória: a combinação de operadores
        # JSONB necessária para casar listas case-insensitive é mais cara do que
        # filtrar um punhado de linhas aqui.
        fetch_limit = limit * 4 if attributes else limit
        statement = statement.offset(offset).limit(fetch_limit)

        result = await self.session.execute(statement)
        products = list(result.scalars().unique().all())

        if attributes:
            products = [product for product in products if product.matches_attributes(attributes)][
                :limit
            ]

        logger.debug(
            "Busca no catálogo concluída",
            store_id=str(store_id),
            query=cleaned_query,
            results=len(products),
        )
        return products[:limit]

    def _apply_text_search(
        self, statement: Select[tuple[Product]], query: str
    ) -> tuple[Select[tuple[Product]], bool]:
        """Aplica a busca textual conforme o dialeto.

        Returns:
            Tupla ``(consulta, usou_ranking)``.
        """
        if self._is_postgres:
            ts_query = func.plainto_tsquery("portuguese", query)
            statement = statement.where(
                or_(
                    Product.search_vector.op("@@")(ts_query),
                    Product.name.ilike(f"%{query}%"),
                )
            ).order_by(
                func.ts_rank(
                    func.coalesce(
                        Product.search_vector, func.to_tsvector("portuguese", text("''"))
                    ),
                    ts_query,
                ).desc(),
                Product.is_bestseller.desc(),
            )
            return statement, True

        # Sem o unaccent do PostgreSQL, remover acentos do termo o impediria de
        # casar com o valor acentuado da coluna; aqui só normalizamos a caixa.
        terms = [term for term in query.lower().split() if len(term) >= 3]
        if not terms:
            terms = [query]
        conditions = [
            or_(
                Product.name.ilike(f"%{term}%"),
                Product.description.ilike(f"%{term}%"),
                Product.category.ilike(f"%{term}%"),
                Product.brand.ilike(f"%{term}%"),
            )
            for term in terms
        ]
        return statement.where(or_(*conditions)), False

    def _apply_tag_filter(
        self, statement: Select[tuple[Product]], tags: list[str]
    ) -> Select[tuple[Product]]:
        """Filtra por tags respeitando o tipo da coluna em cada dialeto."""
        if self._is_postgres:
            return statement.where(Product.tags.overlap(tags))
        conditions = [Product.tags.cast(text("TEXT")).ilike(f'%"{tag}"%') for tag in tags]
        return statement.where(or_(*conditions))

    async def get_product_by_id(
        self, store_id: uuid.UUID, product_id: uuid.UUID | str
    ) -> Product | None:
        """Busca um produto pelo ID dentro da loja."""
        parsed = parse_uuid(product_id)
        if parsed is None:
            return None
        result = await self.session.execute(self._base_query(store_id).where(Product.id == parsed))
        return result.scalar_one_or_none()

    async def get_products_by_ids(
        self, store_id: uuid.UUID, product_ids: list[uuid.UUID | str]
    ) -> list[Product]:
        """Busca vários produtos preservando a ordem solicitada."""
        parsed = [pid for pid in (parse_uuid(item) for item in product_ids) if pid is not None]
        if not parsed:
            return []

        result = await self.session.execute(
            self._base_query(store_id).where(Product.id.in_(parsed))
        )
        found = {product.id: product for product in result.scalars().unique().all()}
        return [found[pid] for pid in parsed if pid in found]

    async def get_product_by_sku(self, store_id: uuid.UUID, sku: str) -> Product | None:
        """Busca um produto pelo SKU dentro da loja."""
        result = await self.session.execute(
            self._base_query(store_id).where(func.lower(Product.sku) == sku.strip().lower())
        )
        return result.scalar_one_or_none()

    # --------------------------------------------------------- recomendação
    async def get_related_products(
        self,
        store_id: uuid.UUID,
        product_id: uuid.UUID,
        *,
        relation: RelationType = RelationType.CROSS_SELL,
        limit: int = MAX_RELATED_PRODUCTS,
    ) -> list[Product]:
        """Retorna produtos para cross-sell ou up-sell.

        Usa a curadoria manual do produto quando existe; caso contrário infere:
        cross-sell busca a mesma categoria em faixa de preço similar, up-sell
        busca itens mais caros na mesma categoria.
        """
        product = await self.get_product_by_id(store_id, product_id)
        if product is None:
            return []

        curated_ids = (
            product.related_product_ids
            if relation is RelationType.CROSS_SELL
            else product.upsell_product_ids
        )
        if curated_ids:
            curated = await self.get_products_by_ids(store_id, list(curated_ids))
            available = [item for item in curated if item.is_available][:limit]
            if available:
                return available

        statement = self._base_query(store_id).where(
            Product.id != product.id,
            Product.category == product.category,
            or_(
                Product.stock_quantity > Product.reserved_quantity,
                Product.stock_status == StockStatus.PRE_ORDER,
            ),
        )

        if relation is RelationType.UPSELL:
            statement = statement.where(
                Product.sale_price > product.sale_price,
                Product.sale_price <= product.sale_price * Decimal("2.0"),
            ).order_by(Product.sale_price.asc())
        else:
            statement = statement.where(
                Product.sale_price <= product.sale_price * Decimal("1.2")
            ).order_by(Product.is_bestseller.desc(), Product.sales_count.desc())

        result = await self.session.execute(statement.limit(limit))
        return list(result.scalars().unique().all())

    async def get_bestsellers(self, store_id: uuid.UUID, *, limit: int = 5) -> list[Product]:
        """Produtos mais vendidos e disponíveis da loja."""
        statement = (
            self._base_query(store_id)
            .where(Product.stock_quantity > Product.reserved_quantity)
            .order_by(Product.sales_count.desc(), Product.rating.desc())
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return list(result.scalars().unique().all())

    async def get_new_arrivals(self, store_id: uuid.UUID, *, limit: int = 5) -> list[Product]:
        """Lançamentos disponíveis, dos mais recentes aos mais antigos."""
        statement = (
            self._base_query(store_id)
            .where(
                Product.stock_quantity > Product.reserved_quantity,
                or_(
                    Product.is_new.is_(True),
                    Product.created_at >= datetime.now(UTC) - timedelta(days=30),
                ),
            )
            .order_by(Product.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return list(result.scalars().unique().all())

    async def get_featured_for_customer(
        self, store_id: uuid.UUID, customer: Customer | None, *, limit: int = 5
    ) -> list[Product]:
        """Destaques personalizados pelo histórico do cliente.

        Sem histórico, cai para os destaques gerais da loja — a recomendação
        genérica é preferível a nenhuma.
        """
        favorite_categories: list[str] = []
        if customer is not None:
            summary = customer.history_summary or {}
            favorite_categories = [
                str(category) for category in (summary.get("favorite_categories") or [])
            ]
            preferences = customer.preferences or {}
            favorite_categories.extend(
                str(category) for category in (preferences.get("categories") or [])
            )

        if favorite_categories:
            statement = (
                self._base_query(store_id)
                .where(
                    func.lower(Product.category).in_(
                        [category.lower() for category in favorite_categories]
                    ),
                    Product.stock_quantity > Product.reserved_quantity,
                )
                .order_by(Product.is_featured.desc(), Product.sales_count.desc())
                .limit(limit)
            )
            result = await self.session.execute(statement)
            personalized = list(result.scalars().unique().all())
            if personalized:
                return personalized

        statement = (
            self._base_query(store_id)
            .where(
                Product.is_featured.is_(True),
                Product.stock_quantity > Product.reserved_quantity,
            )
            .order_by(Product.sales_count.desc())
            .limit(limit)
        )
        result = await self.session.execute(statement)
        featured = list(result.scalars().unique().all())
        return featured or await self.get_bestsellers(store_id, limit=limit)

    # -------------------------------------------------------------- estoque
    async def check_stock(
        self,
        store_id: uuid.UUID,
        product_id: uuid.UUID,
        *,
        quantity: int = 1,
        attributes: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        """Verifica disponibilidade de um produto na quantidade e variação pedidas.

        Returns:
            Tupla ``(disponível, motivo)``; o motivo fica vazio quando disponível.
        """
        product = await self.get_product_by_id(store_id, product_id)
        if product is None:
            return False, "Produto não encontrado"
        if attributes and not product.matches_attributes(attributes):
            described = ", ".join(f"{key}: {value}" for key, value in attributes.items())
            return False, f"Variação indisponível ({described})"
        if product.stock_status is StockStatus.PRE_ORDER:
            return True, ""
        if product.available_quantity < quantity:
            return False, (f"Estoque insuficiente: restam {product.available_quantity} unidade(s)")
        return True, ""

    async def reserve_stock(
        self,
        store_id: uuid.UUID,
        product_id: uuid.UUID,
        quantity: int,
        *,
        conversation_id: uuid.UUID | None = None,
        order_id: uuid.UUID | None = None,
        attributes: dict[str, Any] | None = None,
        minutes: int | None = None,
    ) -> StockReservation:
        """Reserva estoque temporariamente enquanto o cliente decide.

        A linha do produto é travada com ``SELECT ... FOR UPDATE`` para que duas
        conversas simultâneas não reservem a mesma última unidade.

        Args:
            store_id: Loja.
            product_id: Produto a reservar.
            quantity: Quantidade desejada.
            conversation_id: Conversa que originou a reserva.
            order_id: Pedido associado, quando já existir.
            attributes: Variação escolhida.
            minutes: Validade da reserva; usa a config se omitido.

        Returns:
            A :class:`StockReservation` criada.

        Raises:
            NotFoundError: Produto inexistente na loja.
            OutOfStockError: Estoque insuficiente.
        """
        if quantity < 1:
            raise OutOfStockError("quantidade inválida", requested=quantity, available=0)

        statement = select(Product).where(
            Product.id == product_id,
            Product.store_id == store_id,
            Product.deleted_at.is_(None),
        )
        if self._is_postgres:
            statement = statement.with_for_update()

        product = (await self.session.execute(statement)).scalar_one_or_none()
        if product is None:
            raise NotFoundError("Produto", product_id)

        if product.stock_status is not StockStatus.PRE_ORDER:
            if product.available_quantity < quantity:
                raise OutOfStockError(
                    product.name, requested=quantity, available=product.available_quantity
                )
            product.reserved_quantity += quantity
            product.refresh_stock_status()

        reservation = StockReservation(
            store_id=store_id,
            product_id=product_id,
            conversation_id=conversation_id,
            order_id=order_id,
            quantity=quantity,
            attributes=attributes or {},
            expires_at=datetime.now(UTC)
            + timedelta(minutes=minutes or settings.stock_reservation_minutes),
        )
        self.session.add(reservation)
        await self.session.flush()

        logger.info(
            "Estoque reservado",
            store_id=str(store_id),
            product_id=str(product_id),
            quantity=quantity,
            expires_at=reservation.expires_at.isoformat(),
        )
        return reservation

    async def release_reservation(self, reservation_id: uuid.UUID) -> bool:
        """Libera uma reserva específica devolvendo o estoque.

        Returns:
            ``True`` se a reserva estava ativa e foi liberada.
        """
        reservation = await self.session.get(StockReservation, reservation_id)
        if reservation is None or reservation.released_at is not None:
            return False

        await self._return_stock(reservation)
        reservation.release()
        await self.session.flush()
        logger.info("Reserva liberada", reservation_id=str(reservation_id))
        return True

    async def release_conversation_reservations(self, conversation_id: uuid.UUID) -> int:
        """Libera todas as reservas ativas de uma conversa.

        Returns:
            Quantidade de reservas liberadas.
        """
        result = await self.session.execute(
            select(StockReservation).where(
                StockReservation.conversation_id == conversation_id,
                StockReservation.released_at.is_(None),
            )
        )
        reservations = list(result.scalars().all())
        for reservation in reservations:
            await self._return_stock(reservation)
            reservation.release()

        if reservations:
            await self.session.flush()
            logger.info(
                "Reservas da conversa liberadas",
                conversation_id=str(conversation_id),
                count=len(reservations),
            )
        return len(reservations)

    async def release_expired_reservations(self) -> int:
        """Libera reservas vencidas (executada periodicamente pelo Celery).

        Returns:
            Quantidade de reservas liberadas.
        """
        result = await self.session.execute(
            select(StockReservation).where(
                StockReservation.released_at.is_(None),
                StockReservation.expires_at < datetime.now(UTC),
            )
        )
        expired = list(result.scalars().all())
        for reservation in expired:
            await self._return_stock(reservation)
            reservation.release()

        if expired:
            await self.session.flush()
            logger.info("Reservas expiradas liberadas", count=len(expired))
        return len(expired)

    async def _return_stock(self, reservation: StockReservation) -> None:
        """Devolve ao produto a quantidade reservada."""
        product = await self.session.get(Product, reservation.product_id)
        if product is None:
            return
        product.reserved_quantity = max(0, product.reserved_quantity - reservation.quantity)
        product.refresh_stock_status()

    async def commit_stock(self, store_id: uuid.UUID, product_id: uuid.UUID, quantity: int) -> None:
        """Efetiva a venda: baixa o estoque físico e a reserva correspondente.

        Chamado na confirmação do pagamento.
        """
        product = await self.session.get(Product, product_id)
        if product is None or product.store_id != store_id:
            raise NotFoundError("Produto", product_id)

        if product.stock_status is not StockStatus.PRE_ORDER:
            product.stock_quantity = max(0, product.stock_quantity - quantity)
            product.reserved_quantity = max(0, product.reserved_quantity - quantity)
            product.refresh_stock_status()

        product.sales_count += quantity
        await self.session.flush()
        logger.info(
            "Estoque baixado",
            product_id=str(product_id),
            quantity=quantity,
            remaining=product.stock_quantity,
        )

    async def restore_stock(
        self, store_id: uuid.UUID, product_id: uuid.UUID, quantity: int
    ) -> None:
        """Devolve o estoque de um pedido cancelado ou estornado."""
        product = await self.session.get(Product, product_id)
        if product is None or product.store_id != store_id:
            return
        product.stock_quantity += quantity
        product.sales_count = max(0, product.sales_count - quantity)
        product.refresh_stock_status()
        await self.session.flush()

    # ----------------------------------------------------------------- CRUD
    async def count_products(self, store_id: uuid.UUID, *, only_active: bool = True) -> int:
        """Conta os produtos de uma loja."""
        statement = select(func.count(Product.id)).where(Product.store_id == store_id)
        if only_active:
            statement = statement.where(Product.is_active.is_(True), Product.deleted_at.is_(None))
        result = await self.session.execute(statement)
        return int(result.scalar_one())

    async def list_categories(self, store_id: uuid.UUID) -> list[str]:
        """Lista as categorias distintas com produtos ativos."""
        result = await self.session.execute(
            select(Product.category)
            .where(
                Product.store_id == store_id,
                Product.is_active.is_(True),
                Product.deleted_at.is_(None),
            )
            .distinct()
            .order_by(Product.category)
        )
        return [row for row in result.scalars().all() if row]

    async def build_catalog_context(
        self, products: list[Product], *, include_related: bool = True
    ) -> list[dict[str, Any]]:
        """Monta o catálogo enviado ao LLM, com sugestões de complemento.

        Args:
            products: Produtos base já selecionados.
            include_related: Se ``True``, anexa até 2 cross-sells ao primeiro item.

        Returns:
            Lista de dicionários compactos prontos para o prompt.
        """
        context = [product.to_context() for product in products]

        if include_related and products:
            related = await self.get_related_products(products[0].store_id, products[0].id, limit=2)
            known_ids = {item["id"] for item in context}
            for item in related:
                if str(item.id) not in known_ids:
                    entry = item.to_context()
                    entry["sugestao"] = "cross_sell"
                    context.append(entry)
        return context

    async def update_stock(self, store_id: uuid.UUID, sku: str, quantity: int) -> Product | None:
        """Atualiza o estoque de um SKU (usado na sincronização com o ERP).

        Returns:
            O produto atualizado, ou ``None`` se o SKU não existir.
        """
        product = await self.get_product_by_sku(store_id, sku)
        if product is None:
            return None
        product.stock_quantity = max(0, quantity)
        product.refresh_stock_status()
        await self.session.flush()
        return product
