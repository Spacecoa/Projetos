"""Seleção de sensor (etapa 3 do fluxo de interação padrão).

A recomendação considera condições meteorológicas, período do dia, urgência e o
fenômeno observado, e sempre explica o jargão em uma frase.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .modelos import Sensor

LIMIAR_NUVENS_PCT = 40.0

GLOSSARIO = {
    Sensor.SAR: (
        "SAR é um radar que gera imagem própria, enxergando através de nuvens e "
        "à noite."
    ),
    Sensor.OPTICO_MULTIESPECTRAL: (
        "Sensor óptico multiespectral registra a luz refletida em várias faixas, "
        "incluindo faixas invisíveis ao olho humano."
    ),
    Sensor.TERMICO: (
        "Sensor térmico mede o calor emitido pela superfície, útil para detectar "
        "vazamentos e focos de incêndio."
    ),
    Sensor.DEM: (
        "DEM é um modelo digital de elevação, ou seja, um mapa da altura do "
        "terreno."
    ),
    Sensor.SERIE_TEMPORAL: (
        "Série temporal é a comparação da mesma área em várias datas para "
        "evidenciar mudanças."
    ),
}


class Fenomeno(Enum):
    DEFORMACAO_ESTRUTURAL = "Deformação ou recalque estrutural"
    VAZAMENTO_OU_CALOR = "Vazamento, foco de calor ou incêndio"
    INUNDACAO = "Inundação ou lâmina d'água"
    VEGETACAO = "Cobertura vegetal e supressão"
    OCUPACAO_TERRITORIAL = "Ocupação e uso do solo"
    ESTABILIDADE_DE_ENCOSTA = "Estabilidade de encosta e movimentação de massa"
    ESTADO_FISICO_ATIVO = "Estado físico e integridade do ativo"


class Urgencia(Enum):
    ROTINA = "Rotina"
    ALTA = "Alta"
    CRITICA = "Crítica"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class CondicoesColeta:
    cobertura_nuvens_pct: float = 0.0
    periodo_noturno: bool = False
    urgencia: Urgencia = Urgencia.ROTINA
    comparacao_temporal: bool = True

    def __post_init__(self) -> None:
        if not 0.0 <= self.cobertura_nuvens_pct <= 100.0:
            raise ValueError(
                f"Cobertura de nuvens deve estar entre 0 e 100: "
                f"{self.cobertura_nuvens_pct}"
            )


@dataclass(frozen=True)
class RecomendacaoSensor:
    primario: Sensor
    complementares: tuple[Sensor, ...]
    justificativa: str
    revisita_dias: int

    def explicacoes(self) -> list[str]:
        return [
            GLOSSARIO[sensor]
            for sensor in (self.primario, *self.complementares)
            if sensor in GLOSSARIO
        ]


def _revisita(urgencia: Urgencia) -> int:
    return {Urgencia.CRITICA: 1, Urgencia.ALTA: 3, Urgencia.ROTINA: 15}[urgencia]


def recomendar_sensor(
    fenomeno: Fenomeno, condicoes: CondicoesColeta | None = None
) -> RecomendacaoSensor:
    """Recomenda o sensor primário e os complementares para a coleta."""
    condicoes = condicoes or CondicoesColeta()
    complementares: list[Sensor] = []
    motivos: list[str] = []

    optica_inviavel = (
        condicoes.cobertura_nuvens_pct >= LIMIAR_NUVENS_PCT or condicoes.periodo_noturno
    )

    if fenomeno in (Fenomeno.DEFORMACAO_ESTRUTURAL, Fenomeno.ESTABILIDADE_DE_ENCOSTA):
        primario = Sensor.SAR
        motivos.append(
            "interferometria SAR mede deslocamentos milimétricos do terreno e das "
            "estruturas"
        )
        complementares.append(Sensor.DEM)
    elif fenomeno is Fenomeno.VAZAMENTO_OU_CALOR:
        primario = Sensor.TERMICO
        motivos.append("a assinatura térmica evidencia anomalias de temperatura")
        complementares.append(Sensor.SAR if optica_inviavel else Sensor.OPTICO_MULTIESPECTRAL)
    elif fenomeno is Fenomeno.INUNDACAO:
        primario = Sensor.SAR
        motivos.append(
            "a lâmina d'água tem resposta de radar distinta e a coleta independe de "
            "cobertura de nuvens"
        )
    elif optica_inviavel:
        primario = Sensor.SAR
        if condicoes.cobertura_nuvens_pct >= LIMIAR_NUVENS_PCT:
            motivos.append(
                f"cobertura de nuvens estimada em {condicoes.cobertura_nuvens_pct:.0f}% "
                f"inviabiliza a coleta óptica"
            )
        if condicoes.periodo_noturno:
            motivos.append("a janela de coleta é noturna")
        complementares.append(Sensor.OPTICO_MULTIESPECTRAL)
    else:
        primario = Sensor.OPTICO_MULTIESPECTRAL
        motivos.append(
            "as condições permitem coleta óptica, que oferece melhor "
            "interpretabilidade visual"
        )
        if fenomeno is Fenomeno.VEGETACAO:
            motivos.append("índices espectrais de vegetação apoiam a quantificação")

    if condicoes.urgencia is Urgencia.CRITICA and Sensor.SAR not in (
        primario,
        *complementares,
    ):
        complementares.append(Sensor.SAR)
        motivos.append("em urgência crítica o SAR garante coleta independente do tempo")

    if condicoes.comparacao_temporal:
        complementares.append(Sensor.SERIE_TEMPORAL)
        motivos.append("a comparação com a baseline exige série temporal")

    justificativa = "Recomenda-se " + str(primario) + " porque " + "; ".join(motivos) + "."
    return RecomendacaoSensor(
        primario=primario,
        complementares=tuple(dict.fromkeys(complementares)),
        justificativa=justificativa,
        revisita_dias=_revisita(condicoes.urgencia),
    )
