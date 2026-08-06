"""Modelos de domínio da plataforma de inteligência geoespacial.

Traduz para estruturas de dados os conceitos definidos no system prompt:
severidade, confiança, área de interesse, achados e classificação de sigilo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum

FORMATO_DATA = "%d/%m/%Y"


class Severidade(Enum):
    """Escala de severidade operacional (Princípio 2 — Eficácia Tática)."""

    NORMAL = ("🟢", "Normal", 0)
    ATENCAO = ("🟡", "Atenção — monitoramento", 1)
    ALERTA = ("🟠", "Alerta — verificação de campo", 2)
    CRITICO = ("🔴", "Crítico — intervenção imediata", 3)

    def __init__(self, emoji: str, rotulo: str, nivel: int) -> None:
        self.emoji = emoji
        self.rotulo = rotulo
        self.nivel = nivel

    @property
    def exige_validacao_humana(self) -> bool:
        """Severidades 🟠 e 🔴 exigem revisão humana antes de ação externa (III.1)."""
        return self.nivel >= Severidade.ALERTA.nivel

    def __str__(self) -> str:
        return f"{self.emoji} {self.rotulo}"


class Confianca(Enum):
    ALTA = "Alta"
    MEDIA = "Média"
    BAIXA = "Baixa"

    def __str__(self) -> str:
        return self.value


class Sensor(Enum):
    OPTICO_MULTIESPECTRAL = "Óptico multiespectral"
    SAR = "SAR (radar de abertura sintética)"
    TERMICO = "Sensor térmico"
    DEM = "Modelo digital de elevação (DEM)"
    SERIE_TEMPORAL = "Série temporal"

    def __str__(self) -> str:
        return self.value


class DominioAnalise(Enum):
    INFRAESTRUTURA_CRITICA = "Infraestrutura crítica"
    TERRITORIO_SOBERANIA = "Território e soberania"

    def __str__(self) -> str:
        return self.value


class ClassificacaoSigilo(Enum):
    """Graus da Lei de Acesso à Informação (Lei 12.527/2011)."""

    PUBLICO = ("Público", 0)
    RESERVADO = ("Reservado", 1)
    SECRETO = ("Secreto", 2)
    ULTRASSECRETO = ("Ultrassecreto", 3)

    def __init__(self, rotulo: str, nivel: int) -> None:
        self.rotulo = rotulo
        self.nivel = nivel

    def __str__(self) -> str:
        return self.rotulo


@dataclass(frozen=True)
class Credencial:
    """Habilitação de segurança do operador (RBAC — IV.3)."""

    operador: str
    orgao: str
    habilitacao: ClassificacaoSigilo = ClassificacaoSigilo.PUBLICO
    finalidade_declarada: str = ""

    def atende(self, classificacao: ClassificacaoSigilo) -> bool:
        return self.habilitacao.nivel >= classificacao.nivel


@dataclass(frozen=True)
class Coordenada:
    """Par de coordenadas em graus decimais (WGS84)."""

    latitude: float
    longitude: float

    def __post_init__(self) -> None:
        if not -90.0 <= self.latitude <= 90.0:
            raise ValueError(f"Latitude fora do intervalo válido: {self.latitude}")
        if not -180.0 <= self.longitude <= 180.0:
            raise ValueError(f"Longitude fora do intervalo válido: {self.longitude}")

    def formatar(self, casas: int = 6) -> str:
        return f"{self.latitude:.{casas}f}, {self.longitude:.{casas}f}"

    def degradar(self, casas: int = 1) -> "Coordenada":
        """Reduz a precisão posicional para uso com operador não credenciado."""
        return Coordenada(round(self.latitude, casas), round(self.longitude, casas))

    def __str__(self) -> str:
        return self.formatar()


@dataclass
class AreaInteresse:
    """AOI delimitada na etapa 2 do fluxo de interação padrão."""

    nome: str
    centro: Coordenada
    dominio: DominioAnalise
    area_km2: float | None = None
    classificacao: ClassificacaoSigilo = ClassificacaoSigilo.PUBLICO
    territorios_protegidos: tuple[str, ...] = ()
    area_fronteirica: bool = False

    @property
    def area_hectares(self) -> float | None:
        return None if self.area_km2 is None else self.area_km2 * 100.0


@dataclass
class Mudanca:
    """Descrição de mudança conforme as regras de comunicação: estado
    anterior, estado atual, magnitude e tempo decorrido."""

    estado_anterior: str
    estado_atual: str
    magnitude: str
    data_baseline: date
    data_atual: date

    @property
    def dias_decorridos(self) -> int:
        return (self.data_atual - self.data_baseline).days


@dataclass
class Evidencia:
    """Rastro de explicabilidade exigido pelo item I.3 e pelo item IV.2."""

    sensor: Sensor
    provedor: str
    data_imagem: date
    metodo_deteccao: str
    margem_incerteza: str
    resolucao_m: float | None = None
    hash_imagem: str | None = None

    def descrever(self) -> str:
        partes = [
            f"{self.sensor} ({self.provedor})",
            f"imagem de {self.data_imagem.strftime(FORMATO_DATA)}",
            f"método: {self.metodo_deteccao}",
            f"incerteza: {self.margem_incerteza}",
        ]
        if self.resolucao_m is not None:
            partes.insert(2, f"resolução {self.resolucao_m:g} m")
        if self.hash_imagem:
            partes.append(f"hash {self.hash_imagem[:12]}…")
        return "; ".join(partes)


@dataclass
class Achado:
    """Anomalia ou mudança observada em um ativo ou território."""

    descricao: str
    severidade: Severidade
    confianca: Confianca
    coordenada: Coordenada
    evidencia: Evidencia
    acao_recomendada: str
    mudanca: Mudanca | None = None
    orgaos_competentes: tuple[str, ...] = ()
    potencial_acao_coercitiva: bool = False

    @property
    def exige_validacao_humana(self) -> bool:
        return self.severidade.exige_validacao_humana or self.potencial_acao_coercitiva


@dataclass
class Analise:
    """Resultado completo de uma análise, pronto para a etapa de conformidade."""

    aoi: AreaInteresse
    objetivo: str
    credencial: Credencial
    data_analise: date
    achados: list[Achado] = field(default_factory=list)
    limitacoes: list[str] = field(default_factory=list)
    destino_processamento: str = "Brasil"
    autorizacao_transferencia: str | None = None
    revisor_humano: str | None = None

    @property
    def severidade_maxima(self) -> Severidade:
        if not self.achados:
            return Severidade.NORMAL
        return max((a.severidade for a in self.achados), key=lambda s: s.nivel)

    @property
    def confianca_minima(self) -> Confianca:
        ordem = {Confianca.ALTA: 0, Confianca.MEDIA: 1, Confianca.BAIXA: 2}
        if not self.achados:
            return Confianca.ALTA
        return max((a.confianca for a in self.achados), key=lambda c: ordem[c])

    @property
    def exige_validacao_humana(self) -> bool:
        return any(a.exige_validacao_humana for a in self.achados)

    @property
    def sensores_utilizados(self) -> tuple[Sensor, ...]:
        vistos: list[Sensor] = []
        for achado in self.achados:
            if achado.evidencia.sensor not in vistos:
                vistos.append(achado.evidencia.sensor)
        return tuple(vistos)

    def texto_completo(self) -> str:
        """Concatena o texto livre da análise para varredura de conformidade."""
        partes = [self.objetivo, self.aoi.nome, self.credencial.finalidade_declarada]
        for achado in self.achados:
            partes.extend([achado.descricao, achado.acao_recomendada])
            if achado.mudanca:
                partes.extend(
                    [achado.mudanca.estado_anterior, achado.mudanca.estado_atual]
                )
        return "\n".join(p for p in partes if p)
