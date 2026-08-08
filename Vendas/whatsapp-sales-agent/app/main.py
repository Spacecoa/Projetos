"""Aplicação FastAPI: lifespan, middlewares, rotas e handlers de erro."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.v1 import api_router, health_router
from app.config import settings
from app.core.exceptions import AppException
from app.core.logging import logger, setup_logging
from app.core.middleware import setup_middlewares
from app.database import close_redis, dispose_engine, get_redis

#: Descrição exibida no Swagger / ReDoc.
API_DESCRIPTION = """
Agente de vendas inteligente para WhatsApp, multi-tenant, para lojas de varejo.

## Recursos

* **Webhooks** — recebimento de mensagens do WhatsApp, notificações de
  pagamento e atualizações de entrega.
* **Atendimento** — máquina de estados completa do funil de vendas com
  respostas geradas por LLM, cross-sell, up-sell e escalonamento para humano.
* **Catálogo** — CRUD de produtos com busca full-text e controle de estoque
  com reserva temporária.
* **Pedidos** — carrinho, frete, cupons, pagamento (Pix, cartão, boleto) e
  rastreio.
* **Administração** — conversas, fila de atendimento humano, clientes,
  analytics e conformidade com a LGPD.

## Autenticação

Endpoints administrativos exigem um token JWT obtido em `POST /api/v1/auth/login`.
Envie-o no header `Authorization: Bearer <token>`.

Os papéis seguem a hierarquia `admin > manager > attendant > readonly`.

## Multi-tenant

Todos os dados são isolados por loja (`store_id`). O token carrega a loja do
usuário; os webhooks identificam a loja pelo header `X-Store-Slug`.
"""


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Inicializa e encerra os recursos compartilhados do processo.

    Redis e o cliente HTTP são criados uma única vez e reaproveitados por todas
    as requisições — abrir conexão por requisição é o caminho mais rápido para
    esgotar file descriptors sob carga.
    """
    setup_logging()
    started = time.time()

    logger.info(
        "Iniciando aplicação",
        app=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
    )

    app.state.redis = await get_redis()
    app.state.http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=5.0),
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=30),
    )

    if settings.sentry_dsn:
        try:
            import sentry_sdk

            sentry_sdk.init(
                dsn=settings.sentry_dsn,
                environment=settings.environment,
                release=settings.app_version,
                traces_sample_rate=0.1 if settings.is_production else 1.0,
                # Nunca envie corpo de requisição: pode conter dados pessoais.
                send_default_pii=False,
            )
            logger.info("Sentry inicializado")
        except Exception as exc:  # noqa: BLE001 - observabilidade é opcional
            logger.warning("Falha ao inicializar o Sentry", error=str(exc))

    logger.info("Aplicação pronta", startup_seconds=round(time.time() - started, 2))

    try:
        yield
    finally:
        logger.info("Encerrando aplicação")
        await app.state.http_client.aclose()
        await close_redis()
        await dispose_engine()
        logger.info("Recursos liberados")


def create_app() -> FastAPI:
    """Constrói e configura a aplicação FastAPI."""
    application = FastAPI(
        title=settings.app_name,
        description=API_DESCRIPTION,
        version=settings.app_version,
        lifespan=lifespan,
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
        openapi_url="/openapi.json" if not settings.is_production else None,
        contact={"name": "Suporte", "email": settings.admin_notification_email or None},
        license_info={"name": "MIT"},
    )

    setup_middlewares(application)
    register_exception_handlers(application)

    application.include_router(api_router, prefix=settings.api_v1_prefix)
    application.include_router(health_router)

    if settings.prometheus_enabled:
        _register_metrics(application)

    @application.get("/", include_in_schema=False)
    async def root() -> dict[str, Any]:
        """Identificação básica do serviço."""
        return {
            "service": settings.app_name,
            "version": settings.app_version,
            "environment": settings.environment,
            "docs": "/docs" if not settings.is_production else None,
        }

    return application


def register_exception_handlers(application: FastAPI) -> None:
    """Registra os handlers que padronizam o corpo dos erros."""

    @application.exception_handler(AppException)
    async def handle_app_exception(request: Request, exc: AppException) -> JSONResponse:
        """Converte as exceções de domínio em respostas JSON consistentes."""
        log = logger.bind(error_code=exc.error_code, path=request.url.path, details=exc.details)
        if exc.status_code >= 500:
            log.error(exc.message)
        else:
            log.warning(exc.message)

        headers: dict[str, str] = {}
        retry_after = exc.details.get("retry_after")
        if retry_after:
            headers["Retry-After"] = str(retry_after)

        return JSONResponse(status_code=exc.status_code, content=exc.to_dict(), headers=headers)

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Traduz os erros de validação do Pydantic para o formato da API."""
        errors = [
            {
                "field": ".".join(str(part) for part in error.get("loc", [])[1:]),
                "message": error.get("msg", ""),
                "type": error.get("type", ""),
            }
            for error in exc.errors()
        ]
        logger.warning("Erro de validação na requisição", path=request.url.path, errors=errors)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": "validation_error",
                "message": "Os dados enviados são inválidos",
                "details": {"errors": errors},
            },
        )

    @application.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Padroniza também os erros HTTP levantados pelo framework."""
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": f"http_{exc.status_code}",
                "message": str(exc.detail),
                "details": {},
            },
            headers=getattr(exc, "headers", None),
        )

    @application.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        """Rede de segurança: nenhum stack trace vaza para o cliente."""
        logger.exception("Erro não tratado", path=request.url.path)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": "internal_error",
                "message": "Erro interno do servidor",
                "details": {"type": type(exc).__name__} if settings.debug else {},
            },
        )


def _register_metrics(application: FastAPI) -> None:
    """Expõe métricas no formato Prometheus em ``/metrics``."""
    from prometheus_client import (
        CONTENT_TYPE_LATEST,
        Counter,
        Histogram,
        generate_latest,
    )

    requests_total = Counter(
        "http_requests_total",
        "Total de requisições HTTP",
        ["method", "path", "status"],
    )
    request_duration = Histogram(
        "http_request_duration_seconds",
        "Duração das requisições HTTP",
        ["method", "path"],
    )

    @application.middleware("http")
    async def collect_metrics(request: Request, call_next: Any) -> Any:
        """Coleta contagem e latência por rota."""
        if request.url.path == "/metrics":
            return await call_next(request)

        started = time.perf_counter()
        response = await call_next(request)
        elapsed = time.perf_counter() - started

        # Usa o template da rota (/orders/{id}) para não explodir a cardinalidade.
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)

        requests_total.labels(request.method, path, response.status_code).inc()
        request_duration.labels(request.method, path).observe(elapsed)
        return response

    @application.get("/metrics", include_in_schema=False)
    async def metrics() -> PlainTextResponse:
        """Endpoint de scraping do Prometheus."""
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)


app = create_app()


if __name__ == "__main__":  # pragma: no cover - execução direta em desenvolvimento
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",  # noqa: S104 - container escuta em todas as interfaces
        port=8000,
        reload=settings.debug,
        log_config=None,
    )
