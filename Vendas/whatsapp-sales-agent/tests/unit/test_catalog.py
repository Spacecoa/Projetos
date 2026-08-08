"""Testes de busca no catálogo, filtros e controle de estoque."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.exceptions import OutOfStockError
from app.services.catalog_service import CatalogService
from app.utils.constants import RelationType, StockStatus

pytestmark = pytest.mark.unit


class TestSearchProducts:
    """Busca e filtros do catálogo."""

    async def test_busca_por_texto(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.search_products(store.id, query="camiseta")

        assert len(results) >= 2
        assert all("camiseta" in product.name.lower() for product in results)

    async def test_filtro_por_categoria(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.search_products(store.id, category="calças")

        assert len(results) == 1
        assert results[0].sku == "CAL-001"

    async def test_filtro_por_faixa_de_preco(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.search_products(
            store.id, min_price=Decimal("100"), max_price=Decimal("180")
        )

        assert results
        assert all(Decimal("100") <= p.sale_price <= Decimal("180") for p in results)

    async def test_filtro_por_atributos(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.search_products(store.id, attributes={"cor": "azul"})

        assert results
        assert all(product.matches_attributes({"cor": "azul"}) for product in results)

    async def test_esgotados_sao_excluidos_por_padrao(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.search_products(store.id, in_stock_only=True, limit=50)

        assert all(product.sku != "TEN-001" for product in results)

    async def test_esgotados_aparecem_quando_solicitado(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.search_products(store.id, query="casual", in_stock_only=False)

        assert any(product.sku == "TEN-001" for product in results)

    async def test_isolamento_multi_tenant(self, db_session, store, products) -> None:
        """Produtos de outra loja nunca aparecem na busca."""
        import uuid

        from app.models.store import Store

        outra_loja = Store(name="Outra Loja", slug=f"outra-{uuid.uuid4().hex[:6]}")
        db_session.add(outra_loja)
        await db_session.flush()

        service = CatalogService(db_session)
        results = await service.search_products(outra_loja.id, query="camiseta")

        assert results == []

    async def test_limite_de_resultados(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.search_products(store.id, limit=2)

        assert len(results) <= 2

    async def test_produto_removido_nao_aparece(self, db_session, store, product) -> None:
        service = CatalogService(db_session)
        product.soft_delete()
        await db_session.flush()

        assert await service.get_product_by_id(store.id, product.id) is None


class TestProductLookup:
    """Recuperação de produtos por ID e SKU."""

    async def test_busca_por_id(self, db_session, store, product) -> None:
        service = CatalogService(db_session)
        assert (await service.get_product_by_id(store.id, product.id)).sku == "CAM-001"

    async def test_id_invalido_retorna_none(self, db_session, store) -> None:
        service = CatalogService(db_session)
        assert await service.get_product_by_id(store.id, "não-é-uuid") is None

    async def test_busca_por_sku_case_insensitive(self, db_session, store, product) -> None:
        service = CatalogService(db_session)
        assert (await service.get_product_by_sku(store.id, "cam-001")).id == product.id

    async def test_busca_multipla_preserva_ordem(self, db_session, store, products) -> None:
        service = CatalogService(db_session)
        ids = [products[1].id, products[0].id]

        results = await service.get_products_by_ids(store.id, ids)

        assert [product.id for product in results] == ids


class TestRecommendations:
    """Cross-sell, up-sell e destaques."""

    async def test_cross_sell_da_mesma_categoria(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        related = await service.get_related_products(
            store.id, products[0].id, relation=RelationType.CROSS_SELL
        )

        assert all(product.id != products[0].id for product in related)

    async def test_upsell_traz_itens_mais_caros(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        upsells = await service.get_related_products(
            store.id, products[0].id, relation=RelationType.UPSELL
        )

        assert all(product.sale_price > products[0].sale_price for product in upsells)

    async def test_curadoria_manual_tem_prioridade(self, db_session, store, products) -> None:
        service = CatalogService(db_session)
        products[0].related_product_ids = [str(products[1].id)]
        await db_session.flush()

        related = await service.get_related_products(store.id, products[0].id)

        assert related[0].id == products[1].id

    async def test_bestsellers_ordenados_por_vendas(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.get_bestsellers(store.id, limit=3)

        vendas = [product.sales_count for product in results]
        assert vendas == sorted(vendas, reverse=True)

    async def test_destaques_usam_historico_do_cliente(
        self, db_session, store, products, customer
    ) -> None:
        service = CatalogService(db_session)
        customer.history_summary = {"favorite_categories": ["calças"]}
        await db_session.flush()

        results = await service.get_featured_for_customer(store.id, customer)

        assert results
        assert results[0].category == "calças"

    async def test_destaques_sem_historico_caem_no_geral(self, db_session, store, products) -> None:
        service = CatalogService(db_session)

        results = await service.get_featured_for_customer(store.id, None)

        assert results


class TestStock:
    """Verificação, reserva e baixa de estoque."""

    async def test_estoque_suficiente(self, db_session, store, product) -> None:
        service = CatalogService(db_session)

        available, reason = await service.check_stock(store.id, product.id, quantity=5)

        assert available is True
        assert reason == ""

    async def test_estoque_insuficiente(self, db_session, store, product) -> None:
        service = CatalogService(db_session)

        available, reason = await service.check_stock(store.id, product.id, quantity=999)

        assert available is False
        assert "insuficiente" in reason.lower()

    async def test_variacao_indisponivel(self, db_session, store, product) -> None:
        service = CatalogService(db_session)

        available, reason = await service.check_stock(
            store.id, product.id, attributes={"cor": "roxo"}
        )

        assert available is False
        assert "indisponível" in reason.lower()

    async def test_pre_venda_sempre_disponivel(self, db_session, store, product) -> None:
        service = CatalogService(db_session)
        product.stock_quantity = 0
        product.stock_status = StockStatus.PRE_ORDER
        await db_session.flush()

        available, _ = await service.check_stock(store.id, product.id, quantity=10)

        assert available is True

    async def test_reserva_diminui_disponibilidade(self, db_session, store, product) -> None:
        service = CatalogService(db_session)
        original = product.available_quantity

        await service.reserve_stock(store.id, product.id, 3)

        assert product.reserved_quantity == 3
        assert product.available_quantity == original - 3

    async def test_reserva_acima_do_estoque_falha(self, db_session, store, product) -> None:
        service = CatalogService(db_session)

        with pytest.raises(OutOfStockError) as exc:
            await service.reserve_stock(store.id, product.id, 500)

        assert exc.value.details["requested"] == 500

    async def test_liberar_reserva_devolve_estoque(self, db_session, store, product) -> None:
        service = CatalogService(db_session)
        reservation = await service.reserve_stock(store.id, product.id, 4)

        released = await service.release_reservation(reservation.id)

        assert released is True
        assert product.reserved_quantity == 0

    async def test_liberar_reserva_duas_vezes_e_idempotente(
        self, db_session, store, product
    ) -> None:
        service = CatalogService(db_session)
        reservation = await service.reserve_stock(store.id, product.id, 2)

        await service.release_reservation(reservation.id)
        segunda = await service.release_reservation(reservation.id)

        assert segunda is False
        assert product.reserved_quantity == 0

    async def test_reservas_da_conversa_sao_liberadas_juntas(
        self, db_session, store, product, conversation
    ) -> None:
        service = CatalogService(db_session)
        await service.reserve_stock(store.id, product.id, 2, conversation_id=conversation.id)
        await service.reserve_stock(store.id, product.id, 3, conversation_id=conversation.id)

        liberadas = await service.release_conversation_reservations(conversation.id)

        assert liberadas == 2
        assert product.reserved_quantity == 0

    async def test_reservas_expiradas_sao_liberadas(self, db_session, store, product) -> None:
        from datetime import UTC, datetime, timedelta

        service = CatalogService(db_session)
        reservation = await service.reserve_stock(store.id, product.id, 2)
        reservation.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await db_session.flush()

        liberadas = await service.release_expired_reservations()

        assert liberadas == 1
        assert product.reserved_quantity == 0

    async def test_baixa_de_estoque_na_venda(self, db_session, store, product) -> None:
        service = CatalogService(db_session)
        await service.reserve_stock(store.id, product.id, 2)
        estoque_inicial = product.stock_quantity
        vendas_iniciais = product.sales_count

        await service.commit_stock(store.id, product.id, 2)

        assert product.stock_quantity == estoque_inicial - 2
        assert product.reserved_quantity == 0
        assert product.sales_count == vendas_iniciais + 2

    async def test_restaurar_estoque_no_cancelamento(self, db_session, store, product) -> None:
        service = CatalogService(db_session)
        await service.commit_stock(store.id, product.id, 5)
        estoque = product.stock_quantity

        await service.restore_stock(store.id, product.id, 5)

        assert product.stock_quantity == estoque + 5

    async def test_status_recalculado_ao_esgotar(self, db_session, store, product) -> None:
        service = CatalogService(db_session)

        await service.commit_stock(store.id, product.id, product.stock_quantity)

        assert product.stock_status is StockStatus.OUT_OF_STOCK

    async def test_status_de_estoque_baixo(self, db_session, store, product) -> None:
        product.stock_quantity = 4
        product.refresh_stock_status()

        assert product.stock_status is StockStatus.LOW_STOCK

    async def test_atualizacao_por_sku(self, db_session, store, product) -> None:
        service = CatalogService(db_session)

        updated = await service.update_stock(store.id, "CAM-001", 7)

        assert updated is not None
        assert updated.stock_quantity == 7

    async def test_sku_inexistente_retorna_none(self, db_session, store) -> None:
        service = CatalogService(db_session)
        assert await service.update_stock(store.id, "NAO-EXISTE", 5) is None


class TestProductModel:
    """Propriedades derivadas do modelo de produto."""

    def test_percentual_de_desconto(self, product) -> None:
        assert product.discount_percentage == 20

    def test_sem_desconto_quando_preco_igual(self, product) -> None:
        product.base_price = product.sale_price
        assert product.discount_percentage == 0

    def test_imagem_principal(self, product) -> None:
        assert product.main_image == "https://cdn.example.com/cam-001.jpg"

    def test_imagem_cai_para_galeria(self, product) -> None:
        product.images = {"main": None, "gallery": ["https://cdn.example.com/g1.jpg"]}
        assert product.main_image == "https://cdn.example.com/g1.jpg"

    @pytest.mark.parametrize(
        ("atributos", "esperado"),
        [
            ({"cor": "preto"}, True),
            ({"cor": "PRETO"}, True),
            ({"cor": "roxo"}, False),
            ({"cor": "preto", "tamanho": "M"}, True),
            ({"cor": "preto", "tamanho": "XG"}, False),
            ({}, True),
            (None, True),
        ],
    )
    def test_correspondencia_de_atributos(self, product, atributos, esperado) -> None:
        assert product.matches_attributes(atributos) is esperado

    def test_contexto_para_o_llm(self, product) -> None:
        context = product.to_context()

        assert context["nome"] == product.name
        assert context["preco"] == float(product.sale_price)
        assert context["desconto_pct"] == 20
        assert "id" in context
