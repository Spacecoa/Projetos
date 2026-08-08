"""Health checks para liveness, readiness e diagnóstico das dependências."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Response, status

from app.api.deps import RedisClient
from app.config import settings
from app.database import check_database, check_redis
from app.schemas.common import HealthStatus
from app.services.llm_service import LLMService, llm_circuit
from app.services.payment_service import payment_circuit
from app.services.shipping_service import shipping_circuit
from app.services.whatsapp_service import whatsapp_circuit

router = APIRouter(prefix="/health", tags=["health"])


def _base_payload(status_value: str, checks: dict[str, Any]) -> HealthStatus:
    """Monta a resposta padrão dos health checks."""
    return HealthStatus(
        status=status_value,
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        checks=checks,
        timestamp=datetime.now(UTC),
    )


@router.get("", response_model=HealthStatus, summary="Liveness probe")
async def health() -> HealthStatus:
    """Indica que o processo está vivo.

    Não toca em dependências externas: uma liveness que falha por causa do
    banco faz o Kubernetes reiniciar pods saudáveis.
    """
    return _base_payload("healthy", {})


@router.get("/db", response_model=HealthStatus, summary="Saúde do PostgreSQL")
async def health_db(response: Response) -> HealthStatus:
    """Verifica a conectividade com o banco de dados."""
    check = await check_database()
    if check["status"] != "healthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return _base_payload(check["status"], {"database": check})


@router.get("/redis", response_model=HealthStatus, summary="Saúde do Redis")
async def health_redis(response: Response, redis_client: RedisClient) -> HealthStatus:
    """Verifica a conectividade com o Redis."""
    check = await check_redis(redis_client)
    if check["status"] != "healthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return _base_payload(check["status"], {"redis": check})


@router.get("/llm", response_model=HealthStatus, summary="Saúde do provedor de LLM")
async def health_llm(response: Response, redis_client: RedisClient) -> HealthStatus:
    """Verifica o provedor de LLM e o estado do circuit breaker."""
    check = await LLMService(redis_client=redis_client).health_check()
    if check["status"] == "unhealthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return _base_payload(check["status"], {"llm": check})


@router.get("/ready", response_model=HealthStatus, summary="Readiness probe")
async def readiness(response: Response, redis_client: RedisClient) -> HealthStatus:
    """Indica se o processo está pronto para receber tráfego.

    Banco e Redis são obrigatórios: sem eles nenhuma mensagem é atendida.
    """
    database = await check_database()
    redis_check = await check_redis(redis_client)

    ready = database["status"] == "healthy" and redis_check["status"] == "healthy"
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return _base_payload(
        "ready" if ready else "not_ready",
        {"database": database, "redis": redis_check},
    )


@router.get("/circuits", response_model=dict, summary="Estado dos circuit breakers")
async def circuits() -> dict[str, Any]:
    """Estado corrente de todos os circuit breakers do processo."""
    return {
        "llm": llm_circuit.snapshot(),
        "whatsapp": whatsapp_circuit.snapshot(),
        "payment": payment_circuit.snapshot(),
        "shipping": shipping_circuit.snapshot(),
    }
