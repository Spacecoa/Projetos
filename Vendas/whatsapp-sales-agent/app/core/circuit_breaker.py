"""Circuit breaker assíncrono para proteger chamadas a serviços externos.

Estados:

* ``closed``    — tudo normal, chamadas passam.
* ``open``      — falhas consecutivas acima do limiar; chamadas são recusadas
  imediatamente até o fim do período de recuperação.
* ``half_open`` — uma chamada de teste é liberada; se ela passar o circuito
  fecha, se falhar volta a abrir.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from enum import Enum
from typing import Any, TypeVar

from app.core.exceptions import CircuitBreakerOpenError
from app.core.logging import logger

T = TypeVar("T")


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Circuit breaker com estado em memória, seguro para uso concorrente.

    Cada worker mantém seu próprio estado. Isso é intencional: o objetivo é
    proteger o processo local de esperar por um serviço que já se sabe fora do
    ar, e não manter consenso global entre réplicas.
    """

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        recovery_timeout: int = 60,
        expected_exceptions: tuple[type[BaseException], ...] = (Exception,),
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.expected_exceptions = expected_exceptions

        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at: float = 0.0
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ estado
    @property
    def state(self) -> CircuitState:
        """Estado corrente, já considerando a expiração do período aberto."""
        if self._state is CircuitState.OPEN and self._recovery_elapsed():
            return CircuitState.HALF_OPEN
        return self._state

    @property
    def failure_count(self) -> int:
        return self._failure_count

    def _recovery_elapsed(self) -> bool:
        return (time.monotonic() - self._opened_at) >= self.recovery_timeout

    def _retry_after(self) -> int:
        remaining = self.recovery_timeout - (time.monotonic() - self._opened_at)
        return max(1, int(remaining))

    # ------------------------------------------------------------ eventos
    async def record_success(self) -> None:
        """Registra uma chamada bem-sucedida, fechando o circuito."""
        async with self._lock:
            if self._state is not CircuitState.CLOSED:
                logger.info("Circuito fechado novamente", circuit=self.name)
            self._state = CircuitState.CLOSED
            self._failure_count = 0

    async def record_failure(self) -> None:
        """Registra uma falha e abre o circuito ao atingir o limiar."""
        async with self._lock:
            self._failure_count += 1
            if self._failure_count >= self.failure_threshold:
                self._state = CircuitState.OPEN
                self._opened_at = time.monotonic()
                logger.error(
                    "Circuito aberto",
                    circuit=self.name,
                    failures=self._failure_count,
                    recovery_timeout=self.recovery_timeout,
                )

    async def ensure_available(self) -> None:
        """Recusa a chamada se o circuito estiver aberto.

        Raises:
            CircuitBreakerOpenError: Quando o circuito está aberto.
        """
        async with self._lock:
            if self._state is CircuitState.OPEN:
                if self._recovery_elapsed():
                    self._state = CircuitState.HALF_OPEN
                    logger.info(
                        "Circuito em half-open, liberando chamada de teste", circuit=self.name
                    )
                else:
                    raise CircuitBreakerOpenError(self.name, retry_after=self._retry_after())

    async def call(self, func: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        """Executa ``func`` sob a proteção do circuito.

        Raises:
            CircuitBreakerOpenError: Se o circuito estiver aberto.
            Exception: Qualquer exceção propagada por ``func``.
        """
        await self.ensure_available()
        try:
            result = await func(*args, **kwargs)
        except self.expected_exceptions:
            await self.record_failure()
            raise
        await self.record_success()
        return result

    async def reset(self) -> None:
        """Zera o estado do circuito (uso administrativo/testes)."""
        async with self._lock:
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._opened_at = 0.0

    def snapshot(self) -> dict[str, Any]:
        """Estado serializável, exposto pelos endpoints de health."""
        return {
            "name": self.name,
            "state": self.state.value,
            "failures": self._failure_count,
            "threshold": self.failure_threshold,
        }
