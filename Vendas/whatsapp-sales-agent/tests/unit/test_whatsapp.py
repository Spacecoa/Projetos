"""Testes do parsing de webhooks e da formatação de mensagens do WhatsApp."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.services.whatsapp_service import WhatsAppService, build_confirmation_buttons
from app.utils.constants import WHATSAPP_MAX_TEXT_LENGTH, MessageType
from app.utils.formatters import (
    format_address,
    format_cep,
    format_cpf,
    format_currency,
    format_order_items,
    format_phone,
    format_relative_time,
    truncate,
)

pytestmark = pytest.mark.unit


class TestParseInboundWebhook:
    """Normalização dos webhooks dos provedores."""

    def test_mensagem_de_texto_da_evolution(self, evolution_webhook_payload) -> None:
        message = WhatsAppService.parse_inbound_webhook(evolution_webhook_payload)

        assert message is not None
        assert message.phone == "5511999998888"
        assert message.content == "Oi, quero uma camiseta preta tamanho M"
        assert message.message_type is MessageType.TEXT
        assert message.push_name == "Maria"

    def test_ignora_mensagens_proprias(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["key"]["fromMe"] = True

        assert WhatsAppService.parse_inbound_webhook(evolution_webhook_payload) is None

    def test_ignora_grupos(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["key"]["remoteJid"] = "12345@g.us"

        assert WhatsAppService.parse_inbound_webhook(evolution_webhook_payload) is None

    def test_ignora_eventos_de_outro_tipo(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["event"] = "connection.update"

        assert WhatsAppService.parse_inbound_webhook(evolution_webhook_payload) is None

    def test_texto_estendido(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["message"] = {
            "extendedTextMessage": {"text": "resposta citada"}
        }

        message = WhatsAppService.parse_inbound_webhook(evolution_webhook_payload)

        assert message.content == "resposta citada"

    def test_resposta_de_botao(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["message"] = {
            "buttonsResponseMessage": {"selectedDisplayText": "✅ Confirmar"}
        }

        message = WhatsAppService.parse_inbound_webhook(evolution_webhook_payload)

        assert message.content == "✅ Confirmar"
        assert message.message_type is MessageType.BUTTON

    def test_resposta_de_lista(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["message"] = {
            "listResponseMessage": {"title": "Camiseta Básica"}
        }

        message = WhatsAppService.parse_inbound_webhook(evolution_webhook_payload)

        assert message.message_type is MessageType.LIST

    def test_imagem_com_legenda(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["message"] = {
            "imageMessage": {"caption": "esse aqui", "url": "https://cdn/img.jpg"}
        }

        message = WhatsAppService.parse_inbound_webhook(evolution_webhook_payload)

        assert message.message_type is MessageType.IMAGE
        assert message.media_url == "https://cdn/img.jpg"

    def test_audio(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["message"] = {"audioMessage": {"url": "a.ogg"}}

        message = WhatsAppService.parse_inbound_webhook(evolution_webhook_payload)

        assert message.message_type is MessageType.AUDIO

    def test_localizacao(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["message"] = {
            "locationMessage": {"degreesLatitude": -23.5, "degreesLongitude": -46.6}
        }

        message = WhatsAppService.parse_inbound_webhook(evolution_webhook_payload)

        assert message.message_type is MessageType.LOCATION

    def test_webhook_do_twilio(self) -> None:
        payload = {
            "MessageSid": "SM123",
            "From": "whatsapp:+5511999998888",
            "Body": "quero comprar",
            "ProfileName": "Maria",
        }

        message = WhatsAppService.parse_inbound_webhook(payload)

        assert message.phone == "5511999998888"
        assert message.content == "quero comprar"
        assert message.message_id == "SM123"

    def test_payload_vazio(self) -> None:
        assert WhatsAppService.parse_inbound_webhook({}) is None

    def test_telefone_invalido(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["key"]["remoteJid"] = "123@s.whatsapp.net"

        assert WhatsAppService.parse_inbound_webhook(evolution_webhook_payload) is None

    def test_timestamp_em_milissegundos(self, evolution_webhook_payload) -> None:
        evolution_webhook_payload["data"]["messageTimestamp"] = 1_700_000_000_000

        message = WhatsAppService.parse_inbound_webhook(evolution_webhook_payload)

        assert message.timestamp.year == 2023


class TestTextSplitting:
    """Quebra de mensagens longas."""

    def test_texto_curto_nao_e_dividido(self) -> None:
        assert WhatsAppService._split_text("mensagem curta") == ["mensagem curta"]

    def test_texto_longo_e_dividido(self) -> None:
        texto = "\n\n".join(["parágrafo " + "x" * 500 for _ in range(20)])

        partes = WhatsAppService._split_text(texto)

        assert len(partes) > 1
        assert all(len(parte) <= WHATSAPP_MAX_TEXT_LENGTH for parte in partes)

    def test_divisao_preserva_o_conteudo(self) -> None:
        texto = "\n\n".join([f"bloco{i} " + "y" * 400 for i in range(30)])

        partes = WhatsAppService._split_text(texto)

        for i in range(30):
            assert any(f"bloco{i} " in parte for parte in partes)


class TestSendText:
    """Envio com rate limit por destinatário."""

    async def test_telefone_invalido_e_recusado(self) -> None:
        service = WhatsAppService()
        result = await service.send_text("123", "oi")

        assert result.success is False
        assert "inválido" in result.error

    async def test_mensagem_vazia_e_recusada(self) -> None:
        service = WhatsAppService()
        result = await service.send_text("5511999998888", "")

        assert result.success is False

    async def test_rate_limit_por_numero(self, fake_redis, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "whatsapp_send_rate_limit", 2)
        service = WhatsAppService(redis_client=fake_redis)

        async def envio_falso(*_args, **_kwargs):
            from app.services.whatsapp_service import SendResult

            return SendResult(success=True, message_id="x")

        service._dispatch_text = envio_falso  # type: ignore[method-assign]

        for _ in range(2):
            assert (await service.send_text("5511999998888", "oi")).success is True

        excedido = await service.send_text("5511999998888", "oi")
        assert excedido.success is False
        assert "Rate limit" in excedido.error


class TestButtons:
    """Construção de botões de resposta rápida."""

    def test_botoes_de_confirmacao(self) -> None:
        botoes = build_confirmation_buttons()

        assert len(botoes) == 3
        assert botoes[0]["id"] == "confirm:yes"

    def test_botoes_de_produto_limitados_a_tres(self) -> None:
        from app.services.whatsapp_service import build_product_buttons

        produtos = [{"id": str(i), "nome": f"Produto {i}"} for i in range(5)]

        botoes = build_product_buttons(produtos)

        assert len(botoes) == 3
        assert all(len(botao["title"]) <= 20 for botao in botoes)


class TestFormatters:
    """Formatação de valores para as mensagens."""

    @pytest.mark.parametrize(
        ("valor", "esperado"),
        [
            (1234.5, "R$ 1.234,50"),
            (0, "R$ 0,00"),
            (Decimal("79.90"), "R$ 79,90"),
            (1_000_000, "R$ 1.000.000,00"),
            (None, "R$ 0,00"),
        ],
    )
    def test_moeda(self, valor, esperado: str) -> None:
        assert format_currency(valor) == esperado

    def test_telefone(self) -> None:
        assert format_phone("5511999998888") == "(11) 99999-8888"
        assert format_phone("1133334444") == "(11) 3333-4444"

    def test_cep(self) -> None:
        assert format_cep("01310100") == "01310-100"

    def test_cpf_mascarado_por_padrao(self) -> None:
        assert format_cpf("52998224725") == "***.***.***-25"

    def test_cpf_completo_quando_pedido(self) -> None:
        assert format_cpf("52998224725", masked=False) == "529.982.247-25"

    def test_endereco_em_uma_linha(self, customer) -> None:
        texto = format_address(customer.address, one_line=True)

        assert "Avenida Paulista, 1000" in texto
        assert "São Paulo/SP" in texto
        assert "\n" not in texto

    def test_itens_do_pedido(self, order) -> None:
        texto = format_order_items(order.item_list)

        assert "2x Camiseta Básica Algodão" in texto
        assert "cor: preto" in texto

    def test_carrinho_vazio(self) -> None:
        assert format_order_items([]) == "_Carrinho vazio_"

    def test_tempo_relativo(self) -> None:
        from datetime import UTC, datetime, timedelta

        agora = datetime.now(UTC)

        assert format_relative_time(agora - timedelta(seconds=30)) == "agora mesmo"
        assert format_relative_time(agora - timedelta(minutes=5)) == "há 5 minutos"
        assert format_relative_time(agora - timedelta(hours=3)) == "há 3 horas"
        assert format_relative_time(agora - timedelta(days=2)) == "há 2 dias"

    def test_truncamento_preserva_palavras(self) -> None:
        resultado = truncate("Camiseta básica de algodão penteado premium", 25)

        assert len(resultado) <= 25
        assert resultado.endswith("…")
        assert not resultado[:-1].endswith(" ")
