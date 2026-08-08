"""Formatadores para exibição em mensagens de WhatsApp e no painel admin."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from app.utils.validators import only_digits

_MONTHS_PT = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)
_WEEKDAYS_PT = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)


def format_currency(value: Decimal | float | int | None, currency: str = "BRL") -> str:
    """Formata um valor monetário no padrão brasileiro.

    >>> format_currency(1234.5)
    'R$ 1.234,50'
    """
    if value is None:
        value = 0
    amount = Decimal(str(value)).quantize(Decimal("0.01"))
    symbol = {"BRL": "R$", "USD": "US$", "EUR": "€"}.get(currency, currency)
    formatted = f"{amount:,.2f}".replace(",", "@").replace(".", ",").replace("@", ".")
    return f"{symbol} {formatted}"


def format_date(value: datetime | date | None, *, with_time: bool = False) -> str:
    """Formata uma data como ``dd/mm/aaaa`` (opcionalmente com hora)."""
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y %H:%M" if with_time else "%d/%m/%Y")
    return value.strftime("%d/%m/%Y")


def format_date_long(value: datetime | date | None) -> str:
    """Formata a data por extenso: ``12 de março`` / ``sexta-feira, 12 de março``."""
    if value is None:
        return "-"
    target = value.date() if isinstance(value, datetime) else value
    weekday = _WEEKDAYS_PT[target.weekday()]
    return f"{weekday}, {target.day} de {_MONTHS_PT[target.month - 1]}"


def format_relative_time(value: datetime | None, *, now: datetime | None = None) -> str:
    """Descreve há quanto tempo algo aconteceu ("há 5 minutos")."""
    if value is None:
        return "-"
    reference = now or datetime.now(UTC)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)

    seconds = (reference - value).total_seconds()
    if seconds < 0:
        return "agora"
    if seconds < 60:
        return "agora mesmo"
    if seconds < 3600:
        minutes = int(seconds // 60)
        return f"há {minutes} minuto{'s' if minutes > 1 else ''}"
    if seconds < 86400:
        hours = int(seconds // 3600)
        return f"há {hours} hora{'s' if hours > 1 else ''}"
    days = int(seconds // 86400)
    if days < 30:
        return f"há {days} dia{'s' if days > 1 else ''}"
    months = days // 30
    return f"há {months} {'meses' if months > 1 else 'mês'}"


def format_phone(phone: str | None) -> str:
    """Formata um telefone brasileiro como ``(11) 99999-8888``."""
    digits = only_digits(phone)
    if digits.startswith("55") and len(digits) in (12, 13):
        digits = digits[2:]
    if len(digits) == 11:
        return f"({digits[:2]}) {digits[2:7]}-{digits[7:]}"
    if len(digits) == 10:
        return f"({digits[:2]}) {digits[2:6]}-{digits[6:]}"
    return phone or "-"


def format_cep(cep: str | None) -> str:
    """Formata um CEP como ``01310-100``."""
    digits = only_digits(cep)
    return f"{digits[:5]}-{digits[5:]}" if len(digits) == 8 else (cep or "-")


def format_cpf(cpf: str | None, *, masked: bool = True) -> str:
    """Formata um CPF; por padrão mascarado (``***.***.***-99``)."""
    digits = only_digits(cpf)
    if len(digits) != 11:
        return cpf or "-"
    if masked:
        return f"***.***.***-{digits[-2:]}"
    return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"


def format_address(address: dict[str, Any] | None, *, one_line: bool = False) -> str:
    """Formata um endereço para exibição.

    Args:
        address: Dicionário com street/number/complement/district/city/state/zipcode.
        one_line: Se ``True``, junta tudo em uma linha separada por vírgulas.
    """
    if not address:
        return "-"

    street = str(address.get("street") or "").strip()
    number = str(address.get("number") or "s/n").strip()
    complement = str(address.get("complement") or "").strip()
    district = str(address.get("district") or "").strip()
    city = str(address.get("city") or "").strip()
    state = str(address.get("state") or "").strip().upper()
    zipcode = format_cep(address.get("zipcode"))

    first = f"{street}, {number}"
    if complement:
        first += f" - {complement}"

    parts = [first]
    if district:
        parts.append(district)
    if city or state:
        parts.append(f"{city}/{state}".strip("/"))
    parts.append(f"CEP {zipcode}")

    return ", ".join(parts) if one_line else "\n".join(parts)


def format_product_line(product: dict[str, Any], *, index: int | None = None) -> str:
    """Monta a linha de apresentação de um produto no WhatsApp."""
    prefix = f"{index}. " if index is not None else "• "
    name = product.get("nome") or product.get("name") or "Produto"
    price = format_currency(product.get("preco") or product.get("sale_price") or 0)

    line = f"{prefix}*{name}* — {price}"
    discount = int(product.get("desconto_pct") or 0)
    if discount >= 5:
        line += f" _({discount}% OFF)_"
    if product.get("estoque") == "low_stock":
        line += "\n   ⚡ _Últimas unidades!_"
    elif product.get("mais_vendido"):
        line += "\n   🔥 _Mais vendido_"
    return line


def format_order_items(items: list[dict[str, Any]]) -> str:
    """Formata a lista de itens de um pedido/carrinho."""
    if not items:
        return "_Carrinho vazio_"

    lines: list[str] = []
    for item in items:
        quantity = int(item.get("quantity", 1))
        name = item.get("name", "Item")
        total = format_currency(item.get("total") or float(item.get("unit_price", 0)) * quantity)
        line = f"• {quantity}x {name} — {total}"
        attributes = item.get("attributes") or {}
        if attributes:
            details = ", ".join(f"{key}: {value}" for key, value in attributes.items())
            line += f"\n  _{details}_"
        lines.append(line)
    return "\n".join(lines)


def format_percentage(value: float | Decimal | None, *, decimals: int = 1) -> str:
    """Formata uma fração (0-1) como percentual."""
    if value is None:
        return "0%"
    return f"{float(value) * 100:.{decimals}f}".replace(".", ",") + "%"


def truncate(text: str | None, max_length: int = 120, suffix: str = "…") -> str:
    """Corta o texto preservando palavras inteiras quando possível."""
    if not text:
        return ""
    if len(text) <= max_length:
        return text
    cut = text[: max_length - len(suffix)]
    space = cut.rfind(" ")
    if space > max_length * 0.6:
        cut = cut[:space]
    return cut.rstrip() + suffix


def format_duration(seconds: float | None) -> str:
    """Formata uma duração em segundos de forma legível."""
    if seconds is None:
        return "-"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}min {seconds % 60}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60}min"
