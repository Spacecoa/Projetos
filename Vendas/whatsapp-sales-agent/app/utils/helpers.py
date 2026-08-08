"""Funções auxiliares de uso geral."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, TypeVar

T = TypeVar("T")


def utcnow() -> datetime:
    """Instante atual em UTC com timezone explícito."""
    return datetime.now(UTC)


def ensure_utc(value: datetime | None) -> datetime | None:
    """Garante que um datetime tenha timezone UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def minutes_from_now(minutes: int) -> datetime:
    """Instante ``minutes`` minutos no futuro (UTC)."""
    return utcnow() + timedelta(minutes=minutes)


def strip_accents(text: str) -> str:
    """Remove acentos preservando as letras base."""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(char for char in normalized if not unicodedata.combining(char))


def normalize_text(text: str | None) -> str:
    """Normaliza texto para comparação: minúsculo, sem acento, espaços colapsados."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", strip_accents(text).lower()).strip()


def slugify(text: str, *, max_length: int = 80) -> str:
    """Converte um texto em slug seguro para URLs e identificadores."""
    base = re.sub(r"[^a-z0-9]+", "-", normalize_text(text)).strip("-")
    return base[:max_length].rstrip("-") or "item"


def stable_hash(*parts: Any) -> str:
    """Hash SHA-256 determinístico de várias partes — usado em chaves de cache."""
    payload = "|".join(str(part) for part in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parse_uuid(value: Any) -> uuid.UUID | None:
    """Converte um valor em UUID, retornando ``None`` se não for válido."""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def chunked(items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    """Divide uma sequência em blocos de no máximo ``size`` elementos."""
    if size < 1:
        raise ValueError("size deve ser >= 1")
    for start in range(0, len(items), size):
        yield items[start : start + size]


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Mescla dicionários recursivamente sem mutar as entradas."""
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


class JSONEncoder(json.JSONEncoder):
    """Encoder que serializa UUID, datetime, Decimal e enums."""

    def default(self, o: Any) -> Any:
        if isinstance(o, uuid.UUID):
            return str(o)
        if isinstance(o, datetime):
            return o.isoformat()
        if isinstance(o, Decimal):
            return float(o)
        if hasattr(o, "value") and hasattr(o, "name"):  # Enum
            return o.value
        if hasattr(o, "isoformat"):
            return o.isoformat()
        return super().default(o)


def to_json(data: Any) -> str:
    """Serializa em JSON tratando os tipos comuns do domínio."""
    return json.dumps(data, cls=JSONEncoder, ensure_ascii=False)


def safe_json_loads(raw: str | bytes | None, default: Any = None) -> Any:
    """Faz ``json.loads`` devolvendo ``default`` em caso de erro."""
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return default


def extract_json_block(text: str) -> str | None:
    """Extrai o primeiro objeto JSON balanceado presente em um texto.

    Modelos de linguagem costumam devolver o JSON embrulhado em texto ou em
    blocos markdown; esta função localiza o objeto real contando chaves e
    ignorando as que aparecem dentro de strings.

    Args:
        text: Texto possivelmente contendo um objeto JSON.

    Returns:
        A substring JSON, ou ``None`` se nada balanceado for encontrado.
    """
    if not text:
        return None

    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1)

    start = text.find("{")
    if start == -1:
        return None

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def coerce_decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    """Converte um valor para ``Decimal`` com fallback seguro."""
    if value is None or value == "":
        return default
    try:
        return Decimal(str(value))
    except (ValueError, ArithmeticError):
        return default


def first(iterable: Iterable[T], default: T | None = None) -> T | None:
    """Primeiro elemento de um iterável, ou ``default`` se vazio."""
    return next(iter(iterable), default)


def mask_sensitive(value: str | None, *, visible: int = 4) -> str:
    """Mascara um valor mantendo apenas os últimos caracteres visíveis."""
    if not value:
        return ""
    if len(value) <= visible:
        return "*" * len(value)
    return "*" * (len(value) - visible) + value[-visible:]


def build_cache_key(*parts: Any) -> str:
    """Monta uma chave de cache no formato ``parte:parte:parte``."""
    return ":".join(str(part) for part in parts if part is not None)


def pluralize(count: int, singular: str, plural: str | None = None) -> str:
    """Concorda um substantivo com a quantidade ("1 item", "3 itens")."""
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {word}"


def clamp(value: float, minimum: float, maximum: float) -> float:
    """Restringe um número a um intervalo fechado."""
    return max(minimum, min(maximum, value))
