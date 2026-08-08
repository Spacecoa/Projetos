"""Testes dos utilitários: helpers, formatadores e templates de mensagem."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.utils.formatters import (
    format_currency,
    format_date,
    format_date_long,
    format_duration,
    format_percentage,
    format_product_line,
)
from app.utils.helpers import (
    build_cache_key,
    chunked,
    clamp,
    coerce_decimal,
    deep_merge,
    ensure_utc,
    extract_json_block,
    first,
    mask_sensitive,
    minutes_from_now,
    normalize_text,
    parse_uuid,
    pluralize,
    safe_json_loads,
    slugify,
    stable_hash,
    strip_accents,
    to_json,
    utcnow,
)
from app.utils.templating import render_message

pytestmark = pytest.mark.unit


class TestTextHelpers:
    """Normalização e slug."""

    def test_remove_acentos(self) -> None:
        assert strip_accents("camisetão é ótimo") == "camisetao e otimo"

    def test_normaliza_texto(self) -> None:
        assert normalize_text("  CAMISETA   Preta  ") == "camiseta preta"
        assert normalize_text(None) == ""

    @pytest.mark.parametrize(
        ("entrada", "esperado"),
        [
            ("Loja do João", "loja-do-joao"),
            ("Camiseta 100% Algodão!", "camiseta-100-algodao"),
            ("   ", "item"),
        ],
    )
    def test_slug(self, entrada: str, esperado: str) -> None:
        assert slugify(entrada) == esperado

    def test_slug_respeita_o_tamanho(self) -> None:
        assert len(slugify("x" * 200, max_length=20)) <= 20

    def test_hash_estavel(self) -> None:
        assert stable_hash("a", 1) == stable_hash("a", 1)
        assert stable_hash("a", 1) != stable_hash("a", 2)

    def test_mascara_valores(self) -> None:
        assert mask_sensitive("4111111111111111") == "************1111"
        assert mask_sensitive("abc") == "***"
        assert mask_sensitive(None) == ""

    def test_pluralizacao(self) -> None:
        assert pluralize(1, "item", "itens") == "1 item"
        assert pluralize(3, "item", "itens") == "3 itens"
        assert pluralize(2, "produto") == "2 produtos"


class TestDataHelpers:
    """Conversões e estruturas."""

    def test_parse_uuid(self) -> None:
        identifier = uuid.uuid4()

        assert parse_uuid(identifier) == identifier
        assert parse_uuid(str(identifier)) == identifier
        assert parse_uuid("não é uuid") is None
        assert parse_uuid(None) is None

    def test_chunked(self) -> None:
        blocos = list(chunked([1, 2, 3, 4, 5], 2))

        assert blocos == [[1, 2], [3, 4], [5]]

    def test_chunked_recusa_tamanho_invalido(self) -> None:
        with pytest.raises(ValueError):
            list(chunked([1, 2], 0))

    def test_deep_merge_nao_muta(self) -> None:
        base = {"a": 1, "nested": {"x": 1, "y": 2}}

        resultado = deep_merge(base, {"nested": {"y": 99}, "b": 2})

        assert resultado == {"a": 1, "b": 2, "nested": {"x": 1, "y": 99}}
        assert base["nested"]["y"] == 2

    def test_coerce_decimal(self) -> None:
        assert coerce_decimal("10.5") == Decimal("10.5")
        assert coerce_decimal(None) == Decimal("0")
        assert coerce_decimal("abc", Decimal("7")) == Decimal("7")

    def test_first(self) -> None:
        assert first([1, 2, 3]) == 1
        assert first([], "vazio") == "vazio"

    def test_clamp(self) -> None:
        assert clamp(5, 0, 10) == 5
        assert clamp(-3, 0, 10) == 0
        assert clamp(50, 0, 10) == 10

    def test_cache_key_ignora_none(self) -> None:
        assert build_cache_key("llm", None, "abc") == "llm:abc"

    def test_serializacao_json_do_dominio(self) -> None:
        payload = to_json(
            {
                "id": uuid.uuid4(),
                "quando": datetime.now(UTC),
                "valor": Decimal("10.50"),
                "dia": date.today(),
            }
        )

        recuperado = json.loads(payload)
        assert recuperado["valor"] == 10.5

    def test_safe_json_loads(self) -> None:
        assert safe_json_loads('{"a": 1}') == {"a": 1}
        assert safe_json_loads("não é json", {}) == {}
        assert safe_json_loads(None, "padrão") == "padrão"


class TestExtractJsonBlock:
    """Extração do JSON embutido na resposta do modelo."""

    def test_json_puro(self) -> None:
        assert extract_json_block('{"a": 1}') == '{"a": 1}'

    def test_json_em_bloco_markdown(self) -> None:
        assert extract_json_block('```json\n{"a": 1}\n```').strip() == '{"a": 1}'

    def test_json_com_texto_ao_redor(self) -> None:
        assert extract_json_block('Claro! {"a": 1} pronto.') == '{"a": 1}'

    def test_chaves_aninhadas(self) -> None:
        raw = 'texto {"a": {"b": {"c": 1}}} fim'
        assert extract_json_block(raw) == '{"a": {"b": {"c": 1}}}'

    def test_chave_dentro_de_string_nao_confunde(self) -> None:
        raw = '{"message": "use { assim }", "ok": true}'
        assert json.loads(extract_json_block(raw))["ok"] is True

    def test_aspas_escapadas(self) -> None:
        raw = '{"message": "ele disse \\"oi\\""}'
        assert json.loads(extract_json_block(raw))["message"] == 'ele disse "oi"'

    def test_sem_json(self) -> None:
        assert extract_json_block("apenas texto") is None
        assert extract_json_block("") is None

    def test_json_desbalanceado(self) -> None:
        assert extract_json_block('{"a": 1') is None


class TestDateHelpers:
    """Datas e durações."""

    def test_utcnow_tem_timezone(self) -> None:
        assert utcnow().tzinfo is UTC

    def test_ensure_utc(self) -> None:
        ingenuo = datetime(2026, 1, 1, 12, 0)

        assert ensure_utc(ingenuo).tzinfo is UTC
        assert ensure_utc(None) is None

    def test_minutes_from_now(self) -> None:
        futuro = minutes_from_now(30)
        assert timedelta(minutes=29) < (futuro - utcnow()) <= timedelta(minutes=30)

    def test_data_por_extenso(self) -> None:
        texto = format_date_long(date(2026, 3, 12))

        assert "12 de março" in texto
        assert "quinta-feira" in texto

    def test_data_curta(self) -> None:
        assert format_date(date(2026, 3, 12)) == "12/03/2026"
        assert format_date(datetime(2026, 3, 12, 14, 30), with_time=True) == "12/03/2026 14:30"
        assert format_date(None) == "-"

    def test_duracao(self) -> None:
        assert format_duration(45) == "45s"
        assert format_duration(125) == "2min 5s"
        assert format_duration(7325) == "2h 2min"
        assert format_duration(None) == "-"

    def test_percentual(self) -> None:
        assert format_percentage(0.1234) == "12,3%"
        assert format_percentage(None) == "0%"


class TestProductLine:
    """Linha de apresentação de produto no WhatsApp."""

    def test_linha_com_indice(self, product) -> None:
        linha = format_product_line(product.to_context(), index=1)

        assert linha.startswith("1. ")
        assert product.name in linha
        assert "R$ 79,90" in linha

    def test_destaca_o_desconto(self, product) -> None:
        assert "20% OFF" in format_product_line(product.to_context())

    def test_destaca_estoque_baixo(self, product) -> None:
        context = product.to_context()
        context["estoque"] = "low_stock"

        assert "Últimas unidades" in format_product_line(context)

    def test_destaca_mais_vendido(self, product) -> None:
        context = product.to_context()
        context["estoque"] = "in_stock"

        assert "Mais vendido" in format_product_line(context)


class TestMessageTemplates:
    """Renderização dos templates Jinja2 de mensagem."""

    def test_saudacao_de_cliente_novo(self) -> None:
        mensagem = render_message(
            "messages/greeting.jinja2",
            agent_name="Sofia",
            store_name="Loja Teste",
            customer_name=None,
            is_returning=False,
            is_open=True,
            next_opening="",
        )

        assert "Sofia" in mensagem
        assert "Loja Teste" in mensagem
        assert "procurando" in mensagem

    def test_saudacao_de_cliente_recorrente(self) -> None:
        mensagem = render_message(
            "messages/greeting.jinja2",
            agent_name="Sofia",
            store_name="Loja Teste",
            customer_name="Maria",
            is_returning=True,
            is_open=True,
            next_opening="",
        )

        assert "Maria" in mensagem
        assert "de novo" in mensagem

    def test_saudacao_fora_de_horario(self) -> None:
        mensagem = render_message(
            "messages/greeting.jinja2",
            agent_name="Sofia",
            store_name="Loja Teste",
            customer_name=None,
            is_returning=False,
            is_open=False,
            next_opening="amanhã às 09:00",
        )

        assert "amanhã às 09:00" in mensagem

    def test_confirmacao_de_pedido(self, order) -> None:
        from app.utils.formatters import format_address

        mensagem = render_message(
            "messages/order_confirmation.jinja2",
            order_number=order.formatted_number,
            items=order.item_list,
            subtotal=order.subtotal,
            discount=Decimal("0"),
            shipping_cost=Decimal("0"),
            total=order.total,
            address=format_address(order.shipping_address),
            payment_label="Pix",
            estimated_delivery="12/03/2026",
        )

        assert "#000001" in mensagem
        assert "R$ 159,80" in mensagem
        assert "Grátis" in mensagem
        assert "Avenida Paulista" in mensagem

    def test_follow_up_com_escassez(self) -> None:
        mensagem = render_message(
            "messages/follow_up.jinja2",
            customer_name="Maria",
            product_name="Camiseta Básica",
            quantity=1,
            has_low_stock=True,
            store_name="Loja Teste",
        )

        assert "Maria" in mensagem
        assert "Camiseta Básica" in mensagem
        assert "poucas unidades" in mensagem

    def test_aviso_de_envio(self) -> None:
        mensagem = render_message(
            "messages/shipping_update.jinja2",
            order_number="#000001",
            tracking_code="BR123456789BR",
            tracking_url="https://rastreio.example.com",
            estimated_delivery="20/03/2026",
            carrier="Correios",
        )

        assert "BR123456789BR" in mensagem
        assert "Correios" in mensagem

    def test_template_inexistente_devolve_vazio(self) -> None:
        assert render_message("messages/nao-existe.jinja2") == ""

    def test_variavel_faltando_devolve_vazio(self) -> None:
        """StrictUndefined evita mandar "Oi, !" para o cliente."""
        assert render_message("messages/greeting.jinja2") == ""

    def test_filtro_de_moeda_registrado(self) -> None:
        from app.utils.templating import get_environment

        template = get_environment().from_string("{{ valor | currency }}")

        assert template.render(valor=1234.5) == "R$ 1.234,50"


class TestCurrencyFormatting:
    """Moedas além do real."""

    def test_dolar_e_euro(self) -> None:
        assert format_currency(10, "USD") == "US$ 10,00"
        assert format_currency(10, "EUR") == "€ 10,00"

    def test_moeda_desconhecida_usa_o_codigo(self) -> None:
        assert format_currency(10, "GBP") == "GBP 10,00"
