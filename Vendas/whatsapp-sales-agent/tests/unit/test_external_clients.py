"""Testes dos clientes HTTP externos: WhatsApp, pagamento e frete.

Todas as chamadas usam ``httpx.MockTransport`` — nenhuma rede é tocada, mas os
caminhos reais de request/response/erro são exercitados.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.services.payment_service import PaymentService, payment_circuit
from app.services.shipping_service import ShippingService, shipping_circuit
from app.services.whatsapp_service import WhatsAppService, whatsapp_circuit
from app.utils.constants import PaymentMethod, PaymentStatus, ShippingMethod

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
async def circuitos_limpos():
    """Zera os circuitos globais entre os testes."""
    for circuit in (whatsapp_circuit, payment_circuit, shipping_circuit):
        await circuit.reset()
    yield
    for circuit in (whatsapp_circuit, payment_circuit, shipping_circuit):
        await circuit.reset()


def mock_client(handler) -> httpx.AsyncClient:
    """Cliente httpx com transporte controlado pelo teste."""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ---------------------------------------------------------------------------
# WhatsApp
# ---------------------------------------------------------------------------


class TestWhatsAppSending:
    """Envio pela Evolution API e pelo Twilio."""

    async def test_texto_simples(self, fake_redis) -> None:
        chamadas: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            chamadas.append(request)
            return httpx.Response(200, json={"key": {"id": "3EB0ABC"}})

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        result = await service.send_text("5511999998888", "Olá!")

        assert result.success is True
        assert result.message_id == "3EB0ABC"
        assert "/message/sendText/" in str(chamadas[0].url)
        assert json.loads(chamadas[0].content)["number"] == "5511999998888"

    async def test_envio_com_botoes(self, fake_redis) -> None:
        rotas: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            rotas.append(request.url.path)
            return httpx.Response(200, json={"key": {"id": "btn-1"}})

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        result = await service.send_text(
            "5511999998888",
            "Escolha:",
            buttons=[{"id": "a", "title": "Opção A"}, {"id": "b", "title": "Opção B"}],
        )

        assert result.success is True
        assert "sendButtons" in rotas[0]

    async def test_envio_de_lista(self, fake_redis) -> None:
        rotas: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            rotas.append(request.url.path)
            return httpx.Response(200, json={"key": {"id": "list-1"}})

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        result = await service.send_text(
            "5511999998888",
            "Veja as opções:",
            list_options={"title": "Produtos", "button_text": "Ver", "sections": []},
        )

        assert result.success is True
        assert "sendList" in rotas[0]

    async def test_envio_de_midia(self, fake_redis) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "sendMedia" in request.url.path
            return httpx.Response(200, json={"key": {"id": "media-1"}})

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        result = await service.send_media(
            "5511999998888", "https://cdn.example.com/foto.jpg", caption="Olha essa!"
        )

        assert result.success is True
        assert result.message_id == "media-1"

    async def test_envio_de_localizacao(self, fake_redis) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "sendLocation" in request.url.path
            return httpx.Response(200, json={"key": {"id": "loc-1"}})

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        result = await service.send_location(
            "5511999998888", -23.56, -46.65, name="Loja", address="Av. Paulista, 1000"
        )

        assert result.success is True

    async def test_marcar_como_lida(self, fake_redis) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "markMessageAsRead" in request.url.path
            return httpx.Response(200, json={})

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)

        assert await service.mark_as_read("5511999998888", "wamid-1") is True

    async def test_indicador_de_digitacao(self, fake_redis) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "sendPresence" in request.url.path
            return httpx.Response(200, json={})

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)

        assert await service.typing_indicator("5511999998888") is True

    async def test_erro_http_vira_falha_controlada(self, fake_redis) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="erro interno da evolution")

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        result = await service.send_text("5511999998888", "oi")

        assert result.success is False
        assert "500" in result.error

    async def test_erro_de_rede_vira_falha_controlada(self, fake_redis) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("conexão recusada")

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        result = await service.send_text("5511999998888", "oi")

        assert result.success is False

    async def test_falhas_abrem_o_circuito(self, fake_redis) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        for _ in range(whatsapp_circuit.failure_threshold):
            await service.send_text("5511999998888", "oi")

        assert whatsapp_circuit.state.value in {"open", "half_open"}

    async def test_mensagem_longa_e_dividida(self, fake_redis) -> None:
        envios: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            envios.append(json.loads(request.content))
            return httpx.Response(200, json={"key": {"id": f"m{len(envios)}"}})

        service = WhatsAppService(client=mock_client(handler), redis_client=fake_redis)
        texto = "\n\n".join(["parágrafo " + "x" * 900 for _ in range(8)])

        result = await service.send_text("5511999998888", texto)

        assert result.success is True
        assert len(envios) > 1

    async def test_envio_pelo_twilio(self, fake_redis) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "twilio.com" in str(request.url)
            return httpx.Response(201, json={"sid": "SM123"})

        service = WhatsAppService(
            client=mock_client(handler), redis_client=fake_redis, api_type="twilio"
        )
        result = await service.send_text("5511999998888", "oi")

        assert result.success is True
        assert result.message_id == "SM123"

    async def test_erro_no_twilio(self, fake_redis) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text="unauthorized")

        service = WhatsAppService(
            client=mock_client(handler), redis_client=fake_redis, api_type="twilio"
        )
        result = await service.send_text("5511999998888", "oi")

        assert result.success is False

    async def test_context_manager_fecha_o_cliente(self) -> None:
        async with WhatsAppService() as service:
            assert service.client is not None
        assert service._client is None


# ---------------------------------------------------------------------------
# Pagamentos
# ---------------------------------------------------------------------------

PIX_RESPONSE = {
    "id": 123456789,
    "status": "pending",
    "transaction_amount": 159.8,
    "point_of_interaction": {
        "transaction_data": {
            "qr_code": "00020126580014BR.GOV.BCB.PIX",
            "qr_code_base64": "aGVsbG8=",
            "ticket_url": "https://mp.example.com/pix/123",
        }
    },
}


class TestPaymentClient:
    """Criação e consulta de cobranças."""

    @pytest.fixture(autouse=True)
    def token_configurado(self, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "mercadopago_access_token", "TEST-token")

    async def test_pix(self, order) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/payments"
            body = json.loads(request.content)
            assert body["payment_method_id"] == "pix"
            assert body["external_reference"] == str(order.id)
            return httpx.Response(201, json=PIX_RESPONSE)

        service = PaymentService(client=mock_client(handler))
        result = await service.create_pix_payment(
            order, payer_email="maria@example.com", payer_cpf="52998224725"
        )

        assert result.success is True
        assert result.method is PaymentMethod.PIX
        assert result.qr_code == "00020126580014BR.GOV.BCB.PIX"
        assert result.expires_at is not None

    async def test_pix_com_idempotencia(self, order) -> None:
        chaves: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            chaves.append(request.headers.get("X-Idempotency-Key", ""))
            return httpx.Response(201, json=PIX_RESPONSE)

        service = PaymentService(client=mock_client(handler))
        await service.create_pix_payment(order)

        assert chaves[0].startswith(str(order.id))

    async def test_boleto(self, order) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                201,
                json={
                    "id": 987,
                    "status": "pending",
                    "transaction_amount": 159.8,
                    "transaction_details": {
                        "external_resource_url": "https://mp.example.com/boleto/987"
                    },
                    "barcode": {"content": "34191790010104351004791020150008"},
                },
            )

        service = PaymentService(client=mock_client(handler))
        result = await service.create_boleto_payment(
            order,
            payer_cpf="529.982.247-25",
            payer_name="Maria Silva",
            address=order.shipping_address,
        )

        assert result.success is True
        assert result.barcode.startswith("34191790")
        assert result.payment_url.endswith("/987")

    async def test_cartao_aprovado(self, order) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            assert body["token"] == "card-token-abc"
            assert body["installments"] == 3
            # O número do cartão jamais é enviado por este serviço.
            assert "card_number" not in body
            return httpx.Response(
                201, json={"id": 555, "status": "approved", "transaction_amount": 159.8}
            )

        service = PaymentService(client=mock_client(handler))
        result = await service.create_card_payment(
            order, card_token="card-token-abc", installments=3
        )

        assert result.success is True
        assert result.status is PaymentStatus.APPROVED

    async def test_cartao_recusado_traz_orientacao(self, order) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                201,
                json={
                    "id": 556,
                    "status": "rejected",
                    "status_detail": "cc_rejected_insufficient_amount",
                    "transaction_amount": 159.8,
                },
            )

        service = PaymentService(client=mock_client(handler))
        result = await service.create_card_payment(order, card_token="tok")

        assert result.success is False
        assert "limite insuficiente" in result.error

    async def test_parcelas_fora_do_intervalo(self, order) -> None:
        from app.core.exceptions import ValidationError

        service = PaymentService(client=mock_client(lambda r: httpx.Response(200)))

        with pytest.raises(ValidationError):
            await service.create_card_payment(order, card_token="tok", installments=99)

    async def test_consulta_de_status(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/payments/123"
            return httpx.Response(
                200,
                json={
                    "id": 123,
                    "status": "approved",
                    "payment_method_id": "pix",
                    "transaction_amount": 159.8,
                },
            )

        service = PaymentService(client=mock_client(handler))
        result = await service.check_payment_status("123")

        assert result.status is PaymentStatus.APPROVED
        assert result.method is PaymentMethod.PIX

    async def test_consulta_sem_id(self) -> None:
        service = PaymentService(client=mock_client(lambda r: httpx.Response(200)))
        result = await service.check_payment_status("")

        assert result.success is False

    async def test_estorno(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/payments/123/refunds"
            return httpx.Response(201, json={"id": 1, "amount": 159.8})

        service = PaymentService(client=mock_client(handler))
        result = await service.refund_payment("123")

        assert result.success is True
        assert result.status is PaymentStatus.REFUNDED

    async def test_estorno_parcial(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert json.loads(request.content)["amount"] == 50.0
            return httpx.Response(201, json={"id": 1, "amount": 50.0})

        service = PaymentService(client=mock_client(handler))
        result = await service.refund_payment("123", amount=Decimal("50.00"))

        assert result.amount == Decimal("50.0")

    async def test_erro_do_provedor(self, order) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"message": "invalid card token"})

        service = PaymentService(client=mock_client(handler))
        result = await service.create_pix_payment(order)

        assert result.success is False
        assert "invalid card token" in result.error

    async def test_timeout(self, order) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("estourou")

        service = PaymentService(client=mock_client(handler))
        result = await service.create_pix_payment(order)

        assert result.success is False

    async def test_token_ausente(self, order, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "mercadopago_access_token", "")
        service = PaymentService(client=mock_client(lambda r: httpx.Response(200)))

        result = await service.create_pix_payment(order)

        assert result.success is False

    async def test_webhook_reconsulta_o_status(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "GET"
            return httpx.Response(
                200,
                json={"id": 123, "status": "approved", "transaction_amount": 159.8},
            )

        service = PaymentService(client=mock_client(handler))
        result = await service.process_webhook({"type": "payment", "data": {"id": "123"}})

        assert result is not None
        assert result.status is PaymentStatus.APPROVED

    async def test_webhook_de_outro_topico_e_ignorado(self) -> None:
        service = PaymentService(client=mock_client(lambda r: httpx.Response(200)))

        assert await service.process_webhook({"type": "plan", "data": {"id": "1"}}) is None

    async def test_webhook_sem_id(self) -> None:
        service = PaymentService(client=mock_client(lambda r: httpx.Response(200)))

        assert await service.process_webhook({"type": "payment", "data": {}}) is None

    async def test_serializacao_nao_expoe_o_payload_bruto(self, order) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(201, json=PIX_RESPONSE)

        service = PaymentService(client=mock_client(handler))
        result = await service.create_pix_payment(order)

        assert "raw" not in result.to_dict()
        assert "qr_code" not in result.to_dict()


# ---------------------------------------------------------------------------
# Frete
# ---------------------------------------------------------------------------


class TestShippingClient:
    """Cotação e rastreio junto aos transportadores."""

    @pytest.fixture
    def itens(self, product) -> list[dict[str, Any]]:
        return [
            {
                "product_id": str(product.id),
                "quantity": 2,
                "unit_price": 79.9,
                "weight_grams": 200,
                "dimensions": {"length_cm": 30, "width_cm": 25, "height_cm": 3},
            }
        ]

    async def test_cotacao_melhor_envio(self, store, itens, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "shipping_provider", "melhor_envio")
        monkeypatch.setattr(settings, "melhor_envio_token", "token-teste")

        def handler(request: httpx.Request) -> httpx.Response:
            assert "shipment/calculate" in request.url.path
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1,
                        "name": "PAC",
                        "price": "24.50",
                        "delivery_time": 7,
                        "company": {"name": "Correios"},
                    },
                    {
                        "id": 2,
                        "name": "SEDEX",
                        "price": "42.10",
                        "delivery_time": 3,
                        "company": {"name": "Correios"},
                    },
                    {"id": 3, "error": "sem cobertura"},
                ],
            )

        service = ShippingService(client=mock_client(handler))
        options = await service.calculate_shipping(
            store=store, destination_zipcode="04567-890", items=itens
        )

        assert len(options) == 2
        assert options[0].price == Decimal("24.50")
        assert options[0].is_estimate is False
        assert options[0].method is ShippingMethod.MELHOR_ENVIO

    async def test_falha_do_melhor_envio_cai_na_estimativa(self, store, itens, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "shipping_provider", "melhor_envio")
        monkeypatch.setattr(settings, "melhor_envio_token", "token-teste")

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="indisponível")

        service = ShippingService(client=mock_client(handler))
        options = await service.calculate_shipping(
            store=store, destination_zipcode="04567890", items=itens
        )

        assert options
        assert all(option.is_estimate for option in options)

    async def test_cotacao_correios(self, store, itens, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "shipping_provider", "correios")
        monkeypatch.setattr(settings, "correios_usuario", "usuario")
        monkeypatch.setattr(settings, "correios_senha", "senha")

        def handler(request: httpx.Request) -> httpx.Response:
            servico = request.url.params.get("coProduto")
            preco = "28,90" if servico == "03298" else "55,40"
            return httpx.Response(200, json={"pcFinal": preco, "prazoEntrega": "6"})

        service = ShippingService(client=mock_client(handler))
        options = await service.calculate_shipping(
            store=store, destination_zipcode="04567890", items=itens
        )

        assert len(options) == 2
        assert options[0].carrier == "Correios"
        assert options[0].price == Decimal("28.90")

    async def test_retirada_na_loja(self, store, itens, monkeypatch) -> None:
        store.shipping_rules = {**store.shipping_rules, "local_pickup": True}

        service = ShippingService()
        options = await service.calculate_shipping(
            store=store, destination_zipcode="01310100", items=itens
        )

        assert any(option.method is ShippingMethod.PICKUP for option in options)
        await service.aclose()

    async def test_rastreio_melhor_envio(self, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "shipping_provider", "melhor_envio")
        monkeypatch.setattr(settings, "melhor_envio_token", "token-teste")

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "abc": {
                        "status": "delivered",
                        "tracking_url": "https://me.example.com/abc",
                        "tracking_events": [
                            {
                                "created_at": "2026-03-10T10:00:00Z",
                                "status": "delivered",
                                "message": "Objeto entregue ao destinatário",
                                "location": "São Paulo/SP",
                            }
                        ],
                    }
                },
            )

        service = ShippingService(client=mock_client(handler))
        info = await service.get_tracking_info("BR123456789BR")

        assert info.delivered is True
        assert info.events[0].location == "São Paulo/SP"

    async def test_rastreio_correios(self, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "shipping_provider", "correios")
        monkeypatch.setattr(settings, "correios_usuario", "usuario")
        monkeypatch.setattr(settings, "correios_senha", "senha")

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "objetos": [
                        {
                            "eventos": [
                                {
                                    "dtHrCriado": "2026-03-10T10:00:00",
                                    "codigo": "BDE",
                                    "descricao": "Objeto entregue ao destinatário",
                                    "unidade": {"nome": "CDD São Paulo"},
                                }
                            ]
                        }
                    ]
                },
            )

        service = ShippingService(client=mock_client(handler))
        info = await service.get_tracking_info("BR123456789BR")

        assert info.delivered is True
        assert "entregue" in info.status.lower()

    async def test_rastreio_com_falha_devolve_link_publico(self, monkeypatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "shipping_provider", "correios")
        monkeypatch.setattr(settings, "correios_usuario", "usuario")

        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("fora do ar")

        service = ShippingService(client=mock_client(handler))
        info = await service.get_tracking_info("BR123456789BR")

        assert info.status == "consulta indisponível"
        assert "rastreamento.correios.com.br" in info.url

    async def test_rastreio_sem_codigo(self) -> None:
        service = ShippingService()

        info = await service.get_tracking_info("")

        assert info.status == "código não informado"
        await service.aclose()

    async def test_mensagem_de_rastreio_formatada(self) -> None:
        from datetime import UTC, datetime

        from app.services.shipping_service import TrackingEvent, TrackingInfo

        info = TrackingInfo(
            code="BR123456789BR",
            status="Objeto entregue",
            delivered=True,
            events=[
                TrackingEvent(
                    date=datetime.now(UTC),
                    status="BDE",
                    description="Objeto entregue ao destinatário",
                    location="São Paulo/SP",
                )
            ],
            url="https://rastreio.example.com",
        )

        mensagem = ShippingService.format_tracking_message(info)

        assert "foi entregue" in mensagem
        assert "BR123456789BR" in mensagem
        assert "São Paulo/SP" in mensagem

    async def test_mensagem_sem_opcoes_de_frete(self) -> None:
        mensagem = ShippingService.format_shipping_options([])
        assert "Não consegui calcular" in mensagem

    async def test_parse_de_datas_variadas(self) -> None:
        from datetime import datetime

        assert isinstance(ShippingService._parse_date("2026-03-10T10:00:00Z"), datetime)
        assert isinstance(ShippingService._parse_date("10/03/2026 10:00"), datetime)
        assert isinstance(ShippingService._parse_date("valor inválido"), datetime)
        assert isinstance(ShippingService._parse_date(None), datetime)
