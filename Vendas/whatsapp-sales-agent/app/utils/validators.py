"""Validadores de documentos e contatos brasileiros.

As funções ``validate_*`` retornam ``bool``; as ``normalize_*`` devolvem o valor
canônico ou ``None`` quando a entrada é inválida.
"""

from __future__ import annotations

import re

#: E-mail: validação pragmática (RFC 5322 completa é impraticável e inútil aqui).
_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
_DIGITS_RE = re.compile(r"\D+")

#: DDDs válidos no Brasil (Anatel).
VALID_DDDS: frozenset[str] = frozenset(
    {
        "11",
        "12",
        "13",
        "14",
        "15",
        "16",
        "17",
        "18",
        "19",
        "21",
        "22",
        "24",
        "27",
        "28",
        "31",
        "32",
        "33",
        "34",
        "35",
        "37",
        "38",
        "41",
        "42",
        "43",
        "44",
        "45",
        "46",
        "47",
        "48",
        "49",
        "51",
        "53",
        "54",
        "55",
        "61",
        "62",
        "63",
        "64",
        "65",
        "66",
        "67",
        "68",
        "69",
        "71",
        "73",
        "74",
        "75",
        "77",
        "79",
        "81",
        "82",
        "83",
        "84",
        "85",
        "86",
        "87",
        "88",
        "89",
        "91",
        "92",
        "93",
        "94",
        "95",
        "96",
        "97",
        "98",
        "99",
    }
)


def only_digits(value: str | None) -> str:
    """Remove tudo que não for dígito."""
    return _DIGITS_RE.sub("", value or "")


# ---------------------------------------------------------------------------
# CPF
# ---------------------------------------------------------------------------


def validate_cpf(cpf: str | None) -> bool:
    """Valida um CPF pelos dígitos verificadores.

    Args:
        cpf: CPF com ou sem máscara.

    Returns:
        ``True`` se os 11 dígitos formam um CPF válido.
    """
    digits = only_digits(cpf)
    if len(digits) != 11 or digits == digits[0] * 11:
        return False

    for position in (9, 10):
        weight = position + 1
        total = sum(int(digits[i]) * (weight - i) for i in range(position))
        check = (total * 10) % 11
        check = 0 if check == 10 else check
        if check != int(digits[position]):
            return False
    return True


def normalize_cpf(cpf: str | None) -> str | None:
    """Retorna o CPF só com dígitos, ou ``None`` se inválido."""
    digits = only_digits(cpf)
    return digits if validate_cpf(digits) else None


def validate_cnpj(cnpj: str | None) -> bool:
    """Valida um CNPJ pelos dígitos verificadores."""
    digits = only_digits(cnpj)
    if len(digits) != 14 or digits == digits[0] * 14:
        return False

    for length in (12, 13):
        # Pesos do CNPJ: 5..2 seguidos de 9..2 (um a mais no segundo dígito).
        weights = list(range(length - 7, 1, -1)) + list(range(9, 1, -1))
        total = sum(
            int(digit) * weight for digit, weight in zip(digits[:length], weights, strict=True)
        )
        remainder = total % 11
        check = 0 if remainder < 2 else 11 - remainder
        if check != int(digits[length]):
            return False
    return True


# ---------------------------------------------------------------------------
# CEP
# ---------------------------------------------------------------------------


def validate_cep(cep: str | None) -> bool:
    """Valida o formato de um CEP (8 dígitos, não todos iguais)."""
    digits = only_digits(cep)
    return len(digits) == 8 and digits != "0" * 8


def normalize_cep(cep: str | None) -> str | None:
    """Retorna o CEP só com dígitos, ou ``None`` se inválido."""
    digits = only_digits(cep)
    return digits if validate_cep(digits) else None


# ---------------------------------------------------------------------------
# Telefone
# ---------------------------------------------------------------------------


def validate_phone(phone: str | None) -> bool:
    """Valida um telefone brasileiro (fixo ou celular, com ou sem DDI).

    Aceita 10 ou 11 dígitos com DDD, ou 12/13 dígitos com o DDI 55.
    """
    digits = only_digits(phone)

    if len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    if len(digits) not in (10, 11):
        return False
    if digits[:2] not in VALID_DDDS:
        return False
    if len(digits) == 11 and digits[2] != "9":
        return False
    return not (len(digits) == 10 and digits[2] not in "2345")


def normalize_phone(phone: str | None, *, country_code: str = "55") -> str | None:
    """Normaliza para o formato E.164 sem ``+`` (ex.: ``5511999998888``).

    Returns:
        Telefone normalizado ou ``None`` se inválido.
    """
    digits = only_digits(phone)
    if not digits:
        return None

    if digits.startswith(country_code) and len(digits) in (12, 13):
        local = digits[len(country_code) :]
    else:
        local = digits

    # A Evolution API às vezes entrega celulares de SP sem o nono dígito.
    if len(local) == 10 and local[:2] in VALID_DDDS and local[2] in "6789":
        local = local[:2] + "9" + local[2:]

    if not validate_phone(local):
        return None
    return country_code + local


# ---------------------------------------------------------------------------
# E-mail
# ---------------------------------------------------------------------------


def validate_email(email: str | None) -> bool:
    """Valida o formato de um endereço de e-mail."""
    if not email or len(email) > 254:
        return False
    return bool(_EMAIL_RE.match(email.strip()))


def normalize_email(email: str | None) -> str | None:
    """Retorna o e-mail em minúsculas, ou ``None`` se inválido."""
    if not email:
        return None
    cleaned = email.strip().lower()
    return cleaned if validate_email(cleaned) else None


# ---------------------------------------------------------------------------
# Endereço
# ---------------------------------------------------------------------------

#: Campos obrigatórios em um endereço de entrega.
REQUIRED_ADDRESS_FIELDS: tuple[str, ...] = ("zipcode", "street", "number", "city", "state")


def validate_address(address: dict | None) -> tuple[bool, list[str]]:
    """Valida um endereço de entrega.

    Args:
        address: Dicionário com as chaves de :data:`REQUIRED_ADDRESS_FIELDS`.

    Returns:
        Tupla ``(válido, lista_de_erros)``.
    """
    from app.utils.constants import BR_STATES

    errors: list[str] = []
    if not address:
        return False, ["Endereço não informado"]

    for field in REQUIRED_ADDRESS_FIELDS:
        if not str(address.get(field) or "").strip():
            errors.append(f"Campo obrigatório ausente: {field}")

    zipcode = address.get("zipcode")
    if zipcode and not validate_cep(zipcode):
        errors.append("CEP inválido")

    state = str(address.get("state") or "").strip().upper()
    if state and state not in BR_STATES:
        errors.append(f"UF inválida: {state}")

    return not errors, errors


def validate_quantity(quantity: int | str | None, *, maximum: int = 999) -> int | None:
    """Valida e converte a quantidade pedida pelo cliente.

    Returns:
        Inteiro entre 1 e ``maximum``, ou ``None`` se inválido.
    """
    try:
        value = int(str(quantity).strip())
    except (TypeError, ValueError):
        return None
    if value < 1 or value > maximum:
        return None
    return value
