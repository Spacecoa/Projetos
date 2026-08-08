"""Middlewares HTTP: request ID, logging estruturado, rate limit e segurança."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import settings
from app.core.exceptions import RateLimitError
from app.core.logging import logger, request_id_ctx, store_id_ctx
from app.core.security import RateLimiter

RequestHandler = Callable[[Request], Awaitable[Response]]

#: Rotas que não passam pelo rate limit por IP (monitoramento e webhooks, que
#: têm limites próprios por telefone/assinatura).
RATE_LIMIT_EXEMPT_PATHS: tuple[str, ...] = (
    "/health",
    "/metrics",
    "/docs",
    "/redoc",
    "/openapi.json",
)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Atribui um ``X-Request-ID`` e o propaga via contextvars e resposta."""

    async def dispatch(self, request: Request, call_next: RequestHandler) -> Response:
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(request_id)
        store_token = store_id_ctx.set(request.headers.get("X-Store-ID", "-"))
        request.state.request_id = request_id
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            request_id_ctx.reset(token)
            store_id_ctx.reset(store_token)


class LoggingMiddleware(BaseHTTPMiddleware):
    """Loga cada requisição com método, rota, status e duração."""

    async def dispatch(self, request: Request, call_next: RequestHandler) -> Response:
        start = time.perf_counter()
        client_host = request.client.host if request.client else "unknown"

        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.perf_counter() - start) * 1000
            logger.exception(
                "Requisição falhou",
                method=request.method,
                path=request.url.path,
                client=client_host,
                duration_ms=round(duration_ms, 2),
            )
            raise

        duration_ms = (time.perf_counter() - start) * 1000
        response.headers["X-Response-Time-Ms"] = f"{duration_ms:.2f}"

        log = logger.bind(
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=round(duration_ms, 2),
            client=client_host,
        )
        if response.status_code >= 500:
            log.error("Requisição concluída com erro do servidor")
        elif response.status_code >= 400:
            log.warning("Requisição concluída com erro do cliente")
        else:
            log.info("Requisição concluída")
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adiciona cabeçalhos de segurança padrão às respostas."""

    async def dispatch(self, request: Request, call_next: RequestHandler) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        if settings.force_https:
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains; preload"
            )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Rate limit por IP usando o Redis compartilhado.

    O cliente Redis é resolvido preguiçosamente a partir do ``app.state`` para
    que o middleware possa ser registrado antes do lifespan abrir a conexão.
    """

    def __init__(self, app: FastAPI, *, limit: int | None = None) -> None:
        super().__init__(app)
        self.limit = limit or settings.rate_limit_per_ip

    @staticmethod
    def _client_identifier(request: Request) -> str:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    async def dispatch(self, request: Request, call_next: RequestHandler) -> Response:
        if request.url.path.startswith(RATE_LIMIT_EXEMPT_PATHS):
            return await call_next(request)

        redis_client = getattr(request.app.state, "redis", None)
        if redis_client is None:
            return await call_next(request)

        limiter = RateLimiter(redis_client, prefix="ratelimit:ip")
        try:
            await limiter.enforce(self._client_identifier(request), limit=self.limit)
        except RateLimitError as exc:
            return JSONResponse(
                status_code=exc.status_code,
                content=exc.to_dict(),
                headers={"Retry-After": str(exc.retry_after)},
            )
        return await call_next(request)


def setup_middlewares(app: FastAPI) -> None:
    """Registra todos os middlewares na ordem correta.

    O Starlette executa os middlewares na ordem inversa do registro, então o
    último adicionado aqui é o primeiro a processar a requisição — por isso o
    contexto de request ID é registrado por último.
    """
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins or ["*"],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-Response-Time-Ms"],
    )

    if settings.is_production:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["*"])

    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(LoggingMiddleware)
    app.add_middleware(RequestContextMiddleware)

    logger.info("Middlewares registrados", rate_limit_per_ip=settings.rate_limit_per_ip)
