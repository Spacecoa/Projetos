"""Renderização dos templates Jinja2 de mensagens."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateNotFound

from app.core.logging import logger
from app.utils.formatters import format_currency, format_date, format_phone

#: Diretório raiz dos templates da aplicação.
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


@lru_cache(maxsize=1)
def get_environment() -> Environment:
    """Ambiente Jinja2 com os filtros de formatação registrados.

    ``StrictUndefined`` faz variável ausente virar erro em vez de string vazia —
    é melhor descobrir no teste do que mandar "Oi, !" para o cliente.
    """
    environment = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=False,  # mensagens de WhatsApp são texto puro, não HTML
        trim_blocks=True,
        lstrip_blocks=True,
        undefined=StrictUndefined,
    )
    environment.filters["currency"] = format_currency
    environment.filters["date"] = format_date
    environment.filters["phone"] = format_phone
    return environment


def render_message(template_name: str, **context: Any) -> str:
    """Renderiza um template de mensagem.

    Args:
        template_name: Caminho relativo, ex.: ``messages/greeting.jinja2``.
        **context: Variáveis do template.

    Returns:
        A mensagem renderizada, com linhas em branco excedentes colapsadas.
        Em caso de erro devolve string vazia — o chamador decide o fallback.
    """
    try:
        template = get_environment().get_template(template_name)
        rendered = template.render(**context)
    except TemplateNotFound:
        logger.error("Template não encontrado", template=template_name)
        return ""
    except Exception as exc:  # noqa: BLE001 - template nunca derruba o envio
        logger.error("Falha ao renderizar template", template=template_name, error=str(exc))
        return ""

    return re.sub(r"\n{3,}", "\n\n", rendered).strip()
