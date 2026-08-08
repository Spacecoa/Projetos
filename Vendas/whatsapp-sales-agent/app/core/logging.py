"""Configuração de logs estruturados em JSON com loguru.

Todo log emitido pela aplicação sai como uma linha JSON contendo o
``request_id`` e o ``store_id`` correntes (quando disponíveis), o que permite
correlacionar uma requisição HTTP com as chamadas de serviço que ela originou.
"""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from typing import Any

from loguru import logger

from app.config import settings

#: Identificador da requisição HTTP corrente (preenchido pelo middleware).
request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
#: Loja corrente (multi-tenant), preenchida ao resolver o tenant.
store_id_ctx: ContextVar[str] = ContextVar("store_id", default="-")

#: Chaves cujo valor nunca deve aparecer nos logs.
SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "senha",
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "apikey",
        "api_key",
        "secret",
        "card_number",
        "cardnumber",
        "card_token",
        "cvv",
        "security_code",
        "cpf",
        "credit_card",
        "numero_cartao",
    }
)


def scrub(data: Any, _depth: int = 0) -> Any:
    """Remove recursivamente valores sensíveis de estruturas antes do log.

    Args:
        data: Estrutura arbitrária (dict, list, escalar).
        _depth: Profundidade corrente, usada para evitar recursão infinita.

    Returns:
        Cópia da estrutura com valores sensíveis substituídos por ``***``.
    """
    if _depth > 6:
        return "<max-depth>"
    if isinstance(data, dict):
        return {
            key: ("***" if str(key).lower() in SENSITIVE_KEYS else scrub(value, _depth + 1))
            for key, value in data.items()
        }
    if isinstance(data, list | tuple):
        return [scrub(item, _depth + 1) for item in data]
    return data


def _json_sink(message: Any) -> None:
    """Serializa o registro do loguru como uma linha JSON em stdout."""
    record = message.record
    payload: dict[str, Any] = {
        "timestamp": record["time"].isoformat(),
        "level": record["level"].name,
        "logger": record["name"],
        "function": record["function"],
        "line": record["line"],
        "message": record["message"],
        "request_id": request_id_ctx.get(),
        "store_id": store_id_ctx.get(),
        "service": settings.app_name,
        "environment": settings.environment,
    }

    extra = {k: v for k, v in record["extra"].items() if k not in {"request_id", "store_id"}}
    if extra:
        payload["context"] = scrub(extra)

    if record["exception"] is not None:
        exc = record["exception"]
        payload["exception"] = {
            "type": exc.type.__name__ if exc.type else None,
            "value": str(exc.value) if exc.value else None,
        }

    sys.stdout.write(json.dumps(payload, default=str, ensure_ascii=False) + "\n")


class InterceptHandler(logging.Handler):
    """Redireciona o ``logging`` padrão (uvicorn, sqlalchemy) para o loguru."""

    def emit(self, record: logging.LogRecord) -> None:  # pragma: no cover - glue
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def setup_logging() -> None:
    """Configura o loguru e captura os loggers da stdlib.

    Em desenvolvimento usa o formato colorido legível; nos demais ambientes
    emite JSON estruturado (uma linha por evento).
    """
    logger.remove()

    if settings.debug and not settings.is_production:
        logger.add(
            sys.stdout,
            level=settings.log_level,
            colorize=True,
            format=(
                "<green>{time:HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | "
                "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
                "<level>{message}</level>"
            ),
        )
    else:
        logger.add(_json_sink, level=settings.log_level, format="{message}")

    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
    for name in (
        "uvicorn",
        "uvicorn.access",
        "uvicorn.error",
        "fastapi",
        "sqlalchemy.engine",
        "celery",
        "httpx",
    ):
        logging_logger = logging.getLogger(name)
        logging_logger.handlers = [InterceptHandler()]
        logging_logger.propagate = False

    logger.info(
        "Logging configurado",
        level=settings.log_level,
        json_output=not (settings.debug and not settings.is_production),
    )


__all__ = ["logger", "request_id_ctx", "scrub", "setup_logging", "store_id_ctx"]
