"""Trilha de auditoria encadeada por hash (Módulos III.2 e IV.2).

Cada registro carrega o hash do anterior, de modo que qualquer alteração
retroativa quebra a cadeia. Identidades entram na cadeia como pseudônimos, o que
permite anonimizar os dados pessoais após o prazo de retenção sem invalidar a
integridade da trilha.
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from .conformidade import mascarar_identificadores

HASH_GENESE = "0" * 64


def _pseudonimo(sal: str, valor: str | None) -> str | None:
    if not valor:
        return None
    return sha256(f"{sal}:{valor}".encode()).hexdigest()[:16]


@dataclass
class RegistroAuditoria:
    indice: int
    momento: str
    acao: str
    recurso: str
    severidade: str
    justificativa: str
    solicitante_pseudonimo: str | None
    revisor_pseudonimo: str | None
    hash_anterior: str
    hash_registro: str = ""
    solicitante: str | None = None
    revisor: str | None = None
    anonimizado: bool = False

    # Campos em claro ficam fora do payload para que a anonimização posterior
    # não invalide a cadeia.
    CAMPOS_VOLATEIS = ("hash_registro", "solicitante", "revisor", "anonimizado")

    def payload(self) -> dict:
        dados = asdict(self)
        for campo in self.CAMPOS_VOLATEIS:
            dados.pop(campo, None)
        return dados

    def calcular_hash(self) -> str:
        bruto = json.dumps(self.payload(), sort_keys=True, ensure_ascii=False)
        return sha256(bruto.encode("utf-8")).hexdigest()

    def anonimizar(self) -> None:
        self.solicitante = None
        self.revisor = None
        self.anonimizado = True

    def serializar(self) -> dict:
        return asdict(self)


@dataclass
class TrilhaAuditoria:
    """Log append-only de análises, consultas e decisões."""

    sal: str = field(default_factory=lambda: secrets.token_hex(16))
    registros: list[RegistroAuditoria] = field(default_factory=list)

    @property
    def ultimo_hash(self) -> str:
        return self.registros[-1].hash_registro if self.registros else HASH_GENESE

    def registrar(
        self,
        acao: str,
        recurso: str,
        solicitante: str,
        justificativa: str,
        severidade: str = "🟢 Normal",
        revisor: str | None = None,
        momento: datetime | None = None,
    ) -> RegistroAuditoria:
        instante = momento or datetime.now(timezone.utc)
        registro = RegistroAuditoria(
            indice=len(self.registros),
            momento=instante.isoformat(timespec="seconds"),
            acao=acao,
            recurso=recurso,
            severidade=severidade,
            justificativa=mascarar_identificadores(justificativa),
            solicitante_pseudonimo=_pseudonimo(self.sal, solicitante),
            revisor_pseudonimo=_pseudonimo(self.sal, revisor),
            hash_anterior=self.ultimo_hash,
            solicitante=solicitante,
            revisor=revisor,
        )
        registro.hash_registro = registro.calcular_hash()
        self.registros.append(registro)
        return registro

    def verificar_integridade(self) -> list[str]:
        """Retorna a lista de inconsistências encontradas; vazia significa íntegra."""
        problemas: list[str] = []
        anterior = HASH_GENESE
        for posicao, registro in enumerate(self.registros):
            if registro.indice != posicao:
                problemas.append(
                    f"Registro na posição {posicao} declara índice {registro.indice}."
                )
            if registro.hash_anterior != anterior:
                problemas.append(
                    f"Registro {registro.indice} não encadeia com o anterior."
                )
            if registro.hash_registro != registro.calcular_hash():
                problemas.append(
                    f"Registro {registro.indice} teve seu conteúdo alterado."
                )
            anterior = registro.hash_registro
        return problemas

    def cadeia_ate(self, indice: int) -> list[RegistroAuditoria]:
        """Auditoria reversa: reconstrói o histórico que levou a um registro."""
        if not 0 <= indice < len(self.registros):
            raise IndexError(f"Registro inexistente: {indice}")
        return self.registros[: indice + 1]

    def anonimizar_anteriores_a(self, limite: datetime) -> int:
        """Aplica a retenção mínima removendo identidades em claro."""
        total = 0
        for registro in self.registros:
            if registro.anonimizado:
                continue
            if datetime.fromisoformat(registro.momento) < limite:
                registro.anonimizar()
                total += 1
        return total

    def exportar(self, caminho: str | os.PathLike[str]) -> Path:
        destino = Path(caminho)
        destino.parent.mkdir(parents=True, exist_ok=True)
        with destino.open("w", encoding="utf-8") as arquivo:
            for registro in self.registros:
                arquivo.write(
                    json.dumps(registro.serializar(), ensure_ascii=False) + "\n"
                )
        return destino

    @classmethod
    def importar(
        cls, caminho: str | os.PathLike[str], sal: str = ""
    ) -> "TrilhaAuditoria":
        trilha = cls(sal=sal)
        with Path(caminho).open(encoding="utf-8") as arquivo:
            for linha in arquivo:
                if linha.strip():
                    trilha.registros.append(RegistroAuditoria(**json.loads(linha)))
        return trilha
