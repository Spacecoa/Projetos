"""Testes de integração da API HTTP: webhooks, autenticação e endpoints admin."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from httpx import ASGITransport

from app.api.deps import get_db, get_redis_client
from app.config import settings
from app.core.security import create_token
from app.main import app as fastapi_app
from app.services.llm_service import llm_circuit
from app.utils.constants import UserRole

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def circuito_limpo():
    await llm_circuit.reset()
    yield
    await llm_circuit.reset()


@pytest.fixture
async def client(db_session, fake_redis) -> AsyncIterator[httpx.AsyncClient]:
    """Cliente HTTP com sessão e Redis substituídos pelos dublês do teste."""

    async def override_db():
        yield db_session

    async def override_redis():
        return fake_redis

    fastapi_app.dependency_overrides[get_db] = override_db
    fastapi_app.dependency_overrides[get_redis_client] = override_redis
    fastapi_app.state.redis = fake_redis

    transport = ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http

    fastapi_app.dependency_overrides.clear()


@pytest.fixture
def auth_headers(admin_user) -> dict[str, str]:
    """Cabeçalho com o token de um administrador."""
    token = create_token(str(admin_user.id), store_id=str(admin_user.store_id), role=UserRole.ADMIN)
    return {"Authorization": f"Bearer {token}"}


def sign(payload: dict[str, Any], secret: str) -> tuple[bytes, str]:
    """Assina o corpo do webhook como o provedor faria."""
    body = json.dumps(payload).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return body, signature


class TestHealthEndpoints:
    """Probes de liveness e readiness."""

    async def test_liveness(self, client) -> None:
        response = await client.get("/health")

        assert response.status_code == 200
        assert response.json()["status"] == "healthy"

    async def test_redis(self, client) -> None:
        response = await client.get("/health/redis")

        assert response.status_code == 200
        assert response.json()["checks"]["redis"]["status"] == "healthy"

    async def test_circuitos(self, client) -> None:
        response = await client.get("/health/circuits")

        assert response.status_code == 200
        assert set(response.json()) == {"llm", "whatsapp", "payment", "shipping"}

    async def test_raiz_identifica_o_servico(self, client) -> None:
        response = await client.get("/")

        assert response.status_code == 200
        assert response.json()["service"] == settings.app_name


class TestAuthentication:
    """Login, RBAC e proteção dos endpoints."""

    async def test_login_com_credenciais_validas(self, client, admin_user) -> None:
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": admin_user.email, "password": "SenhaTeste123"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["access_token"]
        assert body["user"]["role"] == "admin"

    async def test_login_com_senha_errada(self, client, admin_user) -> None:
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": admin_user.email, "password": "errada"},
        )

        assert response.status_code == 401
        assert response.json()["error"] == "authentication_error"

    async def test_login_de_usuario_inexistente(self, client) -> None:
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": "ninguem@teste.com", "password": "SenhaTeste123"},
        )

        assert response.status_code == 401

    async def test_endpoint_protegido_sem_token(self, client) -> None:
        response = await client.get("/api/v1/admin/dashboard")

        assert response.status_code == 401

    async def test_endpoint_protegido_com_token(self, client, auth_headers, store) -> None:
        response = await client.get("/api/v1/admin/dashboard", headers=auth_headers)

        assert response.status_code == 200
        assert "today" in response.json()

    async def test_token_invalido(self, client) -> None:
        response = await client.get(
            "/api/v1/admin/dashboard", headers={"Authorization": "Bearer lixo"}
        )

        assert response.status_code == 401

    async def test_rbac_bloqueia_papel_insuficiente(self, client, attendant_user, store) -> None:
        token = create_token(
            str(attendant_user.id),
            store_id=str(store.id),
            role=UserRole.ATTENDANT,
        )

        response = await client.post(
            "/api/v1/auth/users",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "email": "novo@teste.com",
                "full_name": "Novo Usuário",
                "password": "SenhaNova123",
            },
        )

        assert response.status_code == 403
        assert response.json()["error"] == "authorization_error"

    async def test_me_retorna_o_perfil(self, client, auth_headers, admin_user) -> None:
        response = await client.get("/api/v1/auth/me", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["email"] == admin_user.email


class TestWhatsAppWebhook:
    """Recebimento de mensagens do WhatsApp."""

    async def test_assinatura_invalida_e_recusada(
        self, client, store, evolution_webhook_payload, monkeypatch
    ) -> None:
        monkeypatch.setattr(settings, "whatsapp_webhook_secret", "segredo-do-webhook")

        response = await client.post(
            "/api/v1/webhook/whatsapp",
            json=evolution_webhook_payload,
            headers={"X-Webhook-Signature": "invalida"},
        )

        assert response.status_code == 401
        assert response.json()["error"] == "invalid_webhook_signature"

    async def test_assinatura_valida_e_aceita(
        self, client, store, evolution_webhook_payload, monkeypatch, fake_openai
    ) -> None:
        monkeypatch.setattr(settings, "whatsapp_webhook_secret", "segredo-do-webhook")
        body, signature = sign(evolution_webhook_payload, "segredo-do-webhook")

        response = await client.post(
            "/api/v1/webhook/whatsapp",
            content=body,
            headers={
                "X-Webhook-Signature": signature,
                "Content-Type": "application/json",
                "X-Store-Slug": store.slug,
            },
        )

        assert response.status_code == 200
        assert response.json()["received"] is True

    async def test_evento_ignorado(self, client, store, monkeypatch) -> None:
        monkeypatch.setattr(settings, "whatsapp_webhook_secret", "")

        response = await client.post(
            "/api/v1/webhook/whatsapp",
            json={"event": "connection.update", "data": {}},
        )

        assert response.status_code == 200
        assert response.json()["processed"] is False
        assert response.json()["detail"] == "evento_ignorado"

    async def test_mensagem_propria_e_ignorada(
        self, client, store, evolution_webhook_payload, monkeypatch
    ) -> None:
        monkeypatch.setattr(settings, "whatsapp_webhook_secret", "")
        evolution_webhook_payload["data"]["key"]["fromMe"] = True

        response = await client.post("/api/v1/webhook/whatsapp", json=evolution_webhook_payload)

        assert response.json()["processed"] is False

    async def test_verificacao_por_desafio(self, client) -> None:
        response = await client.get("/api/v1/webhook/whatsapp?hub.challenge=abc123")

        assert response.status_code == 200
        assert response.json()["hub.challenge"] == "abc123"


class TestPaymentWebhook:
    """Notificações de pagamento."""

    async def test_assinatura_invalida_e_recusada(self, client, monkeypatch) -> None:
        monkeypatch.setattr(settings, "mercadopago_webhook_secret", "segredo-mp")

        response = await client.post(
            "/api/v1/webhook/payment",
            json={"type": "payment", "data": {"id": "12345"}},
            headers={"x-signature": "ts=1,v1=falso", "x-request-id": "req-1"},
        )

        assert response.status_code == 401

    async def test_evento_sem_pagamento_e_ignorado(self, client, monkeypatch) -> None:
        monkeypatch.setattr(settings, "mercadopago_webhook_secret", "")

        response = await client.post(
            "/api/v1/webhook/payment", json={"type": "plan", "data": {"id": "1"}}
        )

        assert response.status_code == 200
        assert response.json()["processed"] is False


class TestShippingWebhook:
    """Atualizações de entrega."""

    async def test_atualiza_status_para_entregue(
        self, client, db_session, order, monkeypatch
    ) -> None:
        from app.utils.constants import OrderStatus

        monkeypatch.setattr(settings, "whatsapp_webhook_secret", "")
        order.status = OrderStatus.SHIPPED
        order.tracking_code = "BR123456789BR"
        await db_session.flush()

        response = await client.post(
            "/api/v1/webhook/shipping",
            json={"tracking_code": "BR123456789BR", "status": "delivered"},
        )

        assert response.status_code == 200
        assert response.json()["detail"] == "entregue"
        assert order.status is OrderStatus.DELIVERED

    async def test_rastreio_desconhecido(self, client, monkeypatch) -> None:
        monkeypatch.setattr(settings, "whatsapp_webhook_secret", "")

        response = await client.post(
            "/api/v1/webhook/shipping",
            json={"tracking_code": "XX000000000XX", "status": "delivered"},
        )

        assert response.json()["detail"] == "pedido_não_encontrado"


class TestCatalogAPI:
    """CRUD de produtos."""

    async def test_lista_produtos(self, client, auth_headers, products) -> None:
        response = await client.get("/api/v1/catalog/products", headers=auth_headers)

        assert response.status_code == 200
        body = response.json()
        assert body["total"] >= 4
        assert len(body["items"]) >= 1

    async def test_busca_por_texto(self, client, auth_headers, products) -> None:
        response = await client.get("/api/v1/catalog/products?q=camiseta", headers=auth_headers)

        assert response.status_code == 200
        assert all("amiseta" in item["name"] for item in response.json()["items"])

    async def test_cria_produto(self, client, auth_headers) -> None:
        response = await client.post(
            "/api/v1/catalog/products",
            headers=auth_headers,
            json={
                "sku": "NOVO-001",
                "name": "Produto Novo",
                "category": "testes",
                "base_price": "100.00",
                "sale_price": "89.90",
                "stock_quantity": 10,
            },
        )

        assert response.status_code == 201
        assert response.json()["sku"] == "NOVO-001"

    async def test_sku_duplicado_e_recusado(self, client, auth_headers, product) -> None:
        response = await client.post(
            "/api/v1/catalog/products",
            headers=auth_headers,
            json={
                "sku": product.sku,
                "name": "Duplicado",
                "category": "testes",
                "base_price": "100.00",
                "sale_price": "90.00",
            },
        )

        assert response.status_code == 409

    async def test_preco_de_venda_acima_do_base_e_recusado(self, client, auth_headers) -> None:
        response = await client.post(
            "/api/v1/catalog/products",
            headers=auth_headers,
            json={
                "sku": "INVALIDO",
                "name": "Preço Inválido",
                "category": "testes",
                "base_price": "50.00",
                "sale_price": "99.00",
            },
        )

        assert response.status_code == 422

    async def test_atualiza_produto(self, client, auth_headers, product) -> None:
        response = await client.put(
            f"/api/v1/catalog/products/{product.id}",
            headers=auth_headers,
            json={"stock_quantity": 3},
        )

        assert response.status_code == 200
        assert response.json()["stock_status"] == "low_stock"

    async def test_remocao_e_logica(self, client, auth_headers, product) -> None:
        response = await client.delete(
            f"/api/v1/catalog/products/{product.id}", headers=auth_headers
        )

        assert response.status_code == 200
        assert product.deleted_at is not None

    async def test_produto_inexistente(self, client, auth_headers) -> None:
        import uuid

        response = await client.get(
            f"/api/v1/catalog/products/{uuid.uuid4()}", headers=auth_headers
        )

        assert response.status_code == 404


class TestOrdersAPI:
    """Endpoints de pedidos."""

    async def test_lista_pedidos(self, client, auth_headers, order) -> None:
        response = await client.get("/api/v1/orders", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["total"] == 1

    async def test_filtra_por_status(self, client, auth_headers, order) -> None:
        response = await client.get("/api/v1/orders?status=paid", headers=auth_headers)

        assert response.json()["total"] == 0

    async def test_detalha_pedido(self, client, auth_headers, order) -> None:
        response = await client.get(f"/api/v1/orders/{order.id}", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["order_number"] == 1

    async def test_aplica_cupom(self, client, auth_headers, order, coupon) -> None:
        response = await client.post(
            f"/api/v1/orders/{order.id}/coupon",
            headers=auth_headers,
            json={"code": coupon.code},
        )

        assert response.status_code == 200
        assert response.json()["applied"] is True

    async def test_cancela_pedido(self, client, auth_headers, order) -> None:
        response = await client.delete(
            f"/api/v1/orders/{order.id}?reason=Teste", headers=auth_headers
        )

        assert response.status_code == 200
        assert order.status.value == "cancelled"


class TestAdminAPI:
    """Endpoints administrativos."""

    async def test_lista_conversas(self, client, auth_headers, conversation) -> None:
        response = await client.get("/api/v1/admin/conversations", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["total"] == 1

    async def test_detalha_conversa(self, client, auth_headers, conversation) -> None:
        response = await client.get(
            f"/api/v1/admin/conversations/{conversation.id}", headers=auth_headers
        )

        assert response.status_code == 200
        assert "messages" in response.json()

    async def test_fila_de_handoff_vazia(self, client, auth_headers) -> None:
        response = await client.get("/api/v1/admin/handoff-queue", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["queued"] == 0

    async def test_lista_clientes(self, client, auth_headers, customer) -> None:
        response = await client.get("/api/v1/admin/customers", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["total"] == 1

    async def test_cpf_do_cliente_sai_mascarado(self, client, auth_headers, customer) -> None:
        """PII nunca sai em claro pela API de listagem."""
        response = await client.get("/api/v1/admin/customers", headers=auth_headers)

        cpf = response.json()["items"][0]["cpf"]
        assert cpf == "***.***.***-25"

    async def test_relatorio_de_vendas(self, client, auth_headers) -> None:
        response = await client.get("/api/v1/admin/analytics/sales", headers=auth_headers)

        assert response.status_code == 200
        assert "revenue" in response.json()

    async def test_funil_de_conversao(self, client, auth_headers) -> None:
        response = await client.get("/api/v1/admin/analytics/funnel", headers=auth_headers)

        assert response.status_code == 200
        assert len(response.json()["steps"]) == 6

    async def test_performance_do_agente(self, client, auth_headers) -> None:
        response = await client.get("/api/v1/admin/analytics/performance", headers=auth_headers)

        assert response.status_code == 200
        assert "handoff_rate" in response.json()

    async def test_painel_html(self, client, auth_headers) -> None:
        response = await client.get("/api/v1/admin/dashboard/html", headers=auth_headers)

        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]


class TestLGPD:
    """Exportação e anonimização de dados pessoais."""

    async def test_exportacao_traz_os_dados_completos(self, client, auth_headers, customer) -> None:
        response = await client.get(
            f"/api/v1/admin/customers/{customer.id}/lgpd/export", headers=auth_headers
        )

        assert response.status_code == 200
        body = response.json()
        assert body["customer"]["cpf"] == "52998224725"  # em claro, para o titular
        assert "conversations" in body
        assert "orders" in body

    async def test_anonimizacao_exige_confirmacao(self, client, auth_headers, customer) -> None:
        response = await client.delete(
            f"/api/v1/admin/customers/{customer.id}/lgpd", headers=auth_headers
        )

        assert response.status_code == 422

    async def test_anonimizacao_apaga_os_identificadores(
        self, client, auth_headers, customer
    ) -> None:
        response = await client.delete(
            f"/api/v1/admin/customers/{customer.id}/lgpd?confirm=true",
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert customer.cpf is None
        assert customer.email is None
        assert "anonimizado" in customer.name.lower()
        assert customer.opted_out is True


class TestStoreConfig:
    """Configuração da loja."""

    async def test_le_a_configuracao(self, client, auth_headers, store) -> None:
        response = await client.get("/api/v1/store/config", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["name"] == store.name

    async def test_atualiza_o_tom_de_voz(self, client, auth_headers, store) -> None:
        response = await client.put(
            "/api/v1/store/config",
            headers=auth_headers,
            json={"tone_of_voice": "formal", "agent_name": "Helena"},
        )

        assert response.status_code == 200
        assert response.json()["tone_of_voice"] == "formal"
        assert store.agent_name == "Helena"

    async def test_atendente_nao_altera_a_configuracao(self, client, attendant_user, store) -> None:
        token = create_token(
            str(attendant_user.id), store_id=str(store.id), role=UserRole.ATTENDANT
        )

        response = await client.put(
            "/api/v1/store/config",
            headers={"Authorization": f"Bearer {token}"},
            json={"agent_name": "Invasor"},
        )

        assert response.status_code == 403


class TestErrorHandling:
    """Formato padronizado das respostas de erro."""

    async def test_rota_inexistente(self, client) -> None:
        response = await client.get("/api/v1/nao-existe")

        assert response.status_code == 404
        assert "error" in response.json()

    async def test_erro_de_validacao_lista_os_campos(self, client, auth_headers) -> None:
        response = await client.post(
            "/api/v1/catalog/products", headers=auth_headers, json={"sku": "X"}
        )

        assert response.status_code == 422
        body = response.json()
        assert body["error"] == "validation_error"
        assert body["details"]["errors"]

    async def test_request_id_no_cabecalho(self, client) -> None:
        response = await client.get("/health")

        assert response.headers["X-Request-ID"]
        assert response.headers["X-Response-Time-Ms"]

    async def test_cabecalhos_de_seguranca(self, client) -> None:
        response = await client.get("/health")

        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
