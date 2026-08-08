"""Segurança: hashing de senha, JWT, criptografia AES-256-GCM, rate limit e
sanitização de entrada contra prompt injection.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import bcrypt
import jwt
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import settings
from app.core.exceptions import AuthenticationError, PromptInjectionError, RateLimitError
from app.core.logging import logger
from app.utils.constants import PROMPT_INJECTION_PATTERNS, ROLE_LEVEL, UserRole

# ---------------------------------------------------------------------------
# Senhas
# ---------------------------------------------------------------------------


def hash_password(password: str) -> str:
    """Gera o hash bcrypt de uma senha.

    Args:
        password: Senha em texto puro.

    Returns:
        Hash bcrypt em formato string, pronto para persistir.
    """
    if not password:
        raise ValueError("A senha não pode ser vazia")
    # bcrypt trunca em 72 bytes; pré-hash mantém a entropia de senhas longas.
    digest = hashlib.sha256(password.encode("utf-8")).digest()
    material = base64.b64encode(digest)
    return bcrypt.hashpw(material, bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    """Verifica uma senha contra o hash armazenado (tempo constante)."""
    if not password or not hashed:
        return False
    try:
        digest = hashlib.sha256(password.encode("utf-8")).digest()
        material = base64.b64encode(digest)
        return bcrypt.checkpw(material, hashed.encode("utf-8"))
    except (ValueError, TypeError):
        logger.warning("Hash de senha malformado encontrado")
        return False


# ---------------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------------

TokenType = Literal["access", "refresh"]


def create_token(
    subject: str,
    *,
    store_id: str | None = None,
    role: UserRole | str = UserRole.READONLY,
    token_type: TokenType = "access",
    expires_delta: timedelta | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """Cria um JWT assinado.

    Args:
        subject: Identificador do usuário (``sub``).
        store_id: Loja à qual o token está vinculado (isolamento multi-tenant).
        role: Papel RBAC do usuário.
        token_type: ``access`` ou ``refresh``.
        expires_delta: Validade customizada; usa o padrão da config se omitido.
        extra_claims: Claims adicionais a incluir no payload.

    Returns:
        Token JWT codificado.
    """
    now = datetime.now(UTC)
    if expires_delta is None:
        minutes = (
            settings.access_token_expire_minutes
            if token_type == "access"
            else settings.refresh_token_expire_minutes
        )
        expires_delta = timedelta(minutes=minutes)

    payload: dict[str, Any] = {
        "sub": str(subject),
        "type": token_type,
        "role": role.value if isinstance(role, UserRole) else str(role),
        "iat": int(now.timestamp()),
        "exp": int((now + expires_delta).timestamp()),
        "jti": secrets.token_urlsafe(16),
    }
    if store_id:
        payload["store_id"] = str(store_id)
    if extra_claims:
        payload.update(extra_claims)

    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str, *, expected_type: TokenType | None = "access") -> dict[str, Any]:
    """Valida e decodifica um JWT.

    Raises:
        AuthenticationError: Token expirado, inválido ou de tipo inesperado.
    """
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Token expirado") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthenticationError("Token inválido") from exc

    if expected_type and payload.get("type") != expected_type:
        raise AuthenticationError(f"Esperado token do tipo '{expected_type}'")
    return payload


def has_permission(role: UserRole | str, required: UserRole | str) -> bool:
    """Compara papéis segundo a hierarquia RBAC (admin > manager > attendant > readonly)."""
    try:
        current = ROLE_LEVEL[UserRole(role)]
        needed = ROLE_LEVEL[UserRole(required)]
    except ValueError:
        return False
    return current >= needed


# ---------------------------------------------------------------------------
# Criptografia AES-256-GCM (dados sensíveis em repouso)
# ---------------------------------------------------------------------------

_ENCRYPTION_PREFIX = "enc:v1:"
_NONCE_SIZE = 12


def encrypt_value(plaintext: str) -> str:
    """Criptografa um valor com AES-256-GCM.

    O resultado é ``enc:v1:<base64(nonce || ciphertext || tag)>``, formato
    autoexplicativo que permite detectar valores já criptografados.
    """
    if plaintext is None:
        raise ValueError("Não é possível criptografar None")
    if not plaintext:
        return ""
    if plaintext.startswith(_ENCRYPTION_PREFIX):
        return plaintext

    aesgcm = AESGCM(settings.encryption_key_bytes)
    nonce = os.urandom(_NONCE_SIZE)
    ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return _ENCRYPTION_PREFIX + base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_value(ciphertext: str) -> str:
    """Descriptografa um valor gerado por :func:`encrypt_value`.

    Valores sem o prefixo são devolvidos intactos — isso mantém compatibilidade
    com registros gravados antes da ativação da criptografia.
    """
    if not ciphertext:
        return ""
    if not ciphertext.startswith(_ENCRYPTION_PREFIX):
        return ciphertext

    raw = base64.b64decode(ciphertext[len(_ENCRYPTION_PREFIX) :])
    nonce, payload = raw[:_NONCE_SIZE], raw[_NONCE_SIZE:]
    aesgcm = AESGCM(settings.encryption_key_bytes)
    try:
        return aesgcm.decrypt(nonce, payload, None).decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - chave errada ou dado corrompido
        logger.error("Falha ao descriptografar valor", error=str(exc))
        raise ValueError("Não foi possível descriptografar o valor") from exc


def hash_identifier(value: str) -> str:
    """Hash determinístico (HMAC-SHA256) para buscar dados criptografados.

    Usado para indexar CPF/telefone sem armazenar o valor em claro.
    """
    return hmac.new(
        settings.encryption_key_bytes, value.encode("utf-8"), hashlib.sha256
    ).hexdigest()


# ---------------------------------------------------------------------------
# Assinatura de webhooks
# ---------------------------------------------------------------------------


def verify_hmac_signature(payload: bytes, signature: str, secret: str) -> bool:
    """Compara uma assinatura HMAC-SHA256 em tempo constante.

    Aceita assinaturas com prefixo ``sha256=`` (convenção de vários provedores).
    """
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    received = signature.split("=", 1)[-1].strip()
    return hmac.compare_digest(expected, received)


def verify_mercadopago_signature(
    signature_header: str, request_id: str, data_id: str, secret: str
) -> bool:
    """Valida o header ``x-signature`` do MercadoPago.

    O manifesto assinado é ``id:<data.id>;request-id:<x-request-id>;ts:<ts>;``.
    """
    if not signature_header or not secret:
        return False

    parts = dict(
        piece.split("=", 1)
        for piece in (chunk.strip() for chunk in signature_header.split(","))
        if "=" in piece
    )
    ts, received = parts.get("ts"), parts.get("v1")
    if not ts or not received:
        return False

    manifest = f"id:{data_id};request-id:{request_id};ts:{ts};"
    expected = hmac.new(
        secret.encode("utf-8"), manifest.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, received)


# ---------------------------------------------------------------------------
# Sanitização de entrada / prompt injection
# ---------------------------------------------------------------------------

_INJECTION_RE = re.compile("|".join(PROMPT_INJECTION_PATTERNS), re.IGNORECASE)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def detect_prompt_injection(text: str) -> bool:
    """Indica se o texto contém padrões conhecidos de prompt injection."""
    return bool(text) and bool(_INJECTION_RE.search(text))


def sanitize_user_input(text: str, *, max_length: int = 4000, strict: bool = False) -> str:
    """Higieniza a entrada do cliente antes de enviá-la ao LLM.

    Remove caracteres de controle, limita o tamanho e neutraliza tentativas de
    prompt injection. Em modo ``strict`` a tentativa vira exceção em vez de
    apenas ser mascarada.

    Args:
        text: Texto bruto recebido do cliente.
        max_length: Tamanho máximo mantido.
        strict: Se ``True``, levanta :class:`PromptInjectionError`.

    Returns:
        Texto higienizado.

    Raises:
        PromptInjectionError: Em modo estrito, quando há padrão suspeito.
    """
    if not text:
        return ""

    cleaned = _CONTROL_CHARS_RE.sub("", text).strip()
    cleaned = re.sub(r"\n{4,}", "\n\n\n", cleaned)

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length] + "…"

    if _INJECTION_RE.search(cleaned):
        logger.warning("Tentativa de prompt injection detectada", sample=cleaned[:120])
        if strict:
            raise PromptInjectionError("Entrada rejeitada por conteúdo suspeito")
        cleaned = _INJECTION_RE.sub("[conteúdo removido]", cleaned)

    return cleaned


# ---------------------------------------------------------------------------
# Rate limiting (janela deslizante em Redis)
# ---------------------------------------------------------------------------

#: Script Lua: incrementa o contador da janela e devolve (contagem, ttl).
_RATE_LIMIT_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
local ttl = redis.call('TTL', KEYS[1])
return {current, ttl}
"""


class RateLimiter:
    """Rate limiter de janela fixa apoiado em Redis.

    Uma única chamada Lua garante atomicidade entre o ``INCR`` e o ``EXPIRE``,
    evitando contadores sem TTL quando o processo cai no meio da operação.
    """

    def __init__(self, redis_client: Any, *, prefix: str = "ratelimit") -> None:
        self._redis = redis_client
        self._prefix = prefix

    async def check(
        self, identifier: str, *, limit: int, window_seconds: int = 60
    ) -> tuple[bool, int]:
        """Consome uma unidade da cota do identificador.

        Args:
            identifier: Chave lógica (IP, telefone, ``store:phone``…).
            limit: Máximo de eventos permitidos na janela.
            window_seconds: Duração da janela em segundos.

        Returns:
            Tupla ``(permitido, segundos_para_retry)``. Se o Redis estiver
            indisponível o acesso é permitido (fail-open) — bloquear vendas por
            causa do rate limiter seria pior do que o excesso pontual.
        """
        key = f"{self._prefix}:{identifier}"
        try:
            count, ttl = await self._redis.eval(_RATE_LIMIT_LUA, 1, key, window_seconds)
        except Exception as exc:  # noqa: BLE001 - degradação controlada
            logger.warning("Rate limiter indisponível, liberando request", error=str(exc))
            return True, 0

        retry_after = int(ttl) if int(ttl) > 0 else window_seconds
        return int(count) <= limit, retry_after

    async def enforce(self, identifier: str, *, limit: int, window_seconds: int = 60) -> None:
        """Igual a :meth:`check`, porém levanta :class:`RateLimitError`."""
        allowed, retry_after = await self.check(
            identifier, limit=limit, window_seconds=window_seconds
        )
        if not allowed:
            logger.warning("Rate limit excedido", identifier=identifier, limit=limit)
            raise RateLimitError(retry_after=retry_after)

    async def reset(self, identifier: str) -> None:
        """Zera o contador de um identificador (uso administrativo/testes)."""
        try:
            await self._redis.delete(f"{self._prefix}:{identifier}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao resetar rate limit", error=str(exc))


class InMemoryRateLimiter:
    """Implementação em memória usada em testes e no modo single-process."""

    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}

    async def check(
        self, identifier: str, *, limit: int, window_seconds: int = 60
    ) -> tuple[bool, int]:
        now = time.monotonic()
        window = self._hits.setdefault(identifier, [])
        window[:] = [ts for ts in window if now - ts < window_seconds]
        window.append(now)
        if len(window) > limit:
            return False, int(window_seconds - (now - window[0])) + 1
        return True, 0

    async def enforce(self, identifier: str, *, limit: int, window_seconds: int = 60) -> None:
        allowed, retry_after = await self.check(
            identifier, limit=limit, window_seconds=window_seconds
        )
        if not allowed:
            raise RateLimitError(retry_after=retry_after)

    async def reset(self, identifier: str) -> None:
        self._hits.pop(identifier, None)
