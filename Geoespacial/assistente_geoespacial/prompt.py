"""Acesso ao system prompt canônico da plataforma.

O arquivo `SYSTEM_PROMPT.md` é a fonte única de verdade das diretrizes; o código
deste pacote apenas as torna executáveis e verificáveis.
"""

from __future__ import annotations

import re
from functools import lru_cache
from importlib import resources

ARQUIVO_PROMPT = "SYSTEM_PROMPT.md"


@lru_cache(maxsize=1)
def carregar_system_prompt() -> str:
    return (
        resources.files(__package__).joinpath(ARQUIVO_PROMPT).read_text(encoding="utf-8")
    )


@lru_cache(maxsize=1)
def secoes() -> dict[str, str]:
    """Divide o prompt pelos títulos de primeiro nível."""
    texto = carregar_system_prompt()
    encontrados = list(re.finditer(r"^# (.+)$", texto, flags=re.MULTILINE))
    mapa: dict[str, str] = {}
    for posicao, cabecalho in enumerate(encontrados):
        fim = (
            encontrados[posicao + 1].start()
            if posicao + 1 < len(encontrados)
            else len(texto)
        )
        bruto = texto[cabecalho.end() : fim].strip()
        corpo = re.sub(r"\n-{3,}\s*$", "", bruto).strip()
        mapa[cabecalho.group(1).strip()] = corpo
    return mapa


def restricoes_absolutas() -> list[str]:
    """Lista as regras da seção de restrições absolutas."""
    corpo = secoes().get("RESTRIÇÕES ABSOLUTAS", "")
    return [linha[2:].strip() for linha in corpo.splitlines() if linha.startswith("- ")]
