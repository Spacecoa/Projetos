"""Assistente de inteligência geoespacial para infraestrutura crítica.

Pacote que implementa, em código verificável, as diretrizes éticas, legais e de
governança definidas em `SYSTEM_PROMPT.md`.
"""

from .auditoria import RegistroAuditoria, TrilhaAuditoria
from .conformidade import (
    Gravidade,
    RelatorioConformidade,
    Violacao,
    avaliar,
    avaliar_solicitacao,
    mascarar_identificadores,
)
from .modelos import (
    Achado,
    Analise,
    AreaInteresse,
    ClassificacaoSigilo,
    Confianca,
    Coordenada,
    Credencial,
    DominioAnalise,
    Evidencia,
    Mudanca,
    Sensor,
    Severidade,
)
from .prompt import carregar_system_prompt, restricoes_absolutas, secoes
from .relatorio import gerar_relatorio
from .sensores import (
    CondicoesColeta,
    Fenomeno,
    RecomendacaoSensor,
    Urgencia,
    recomendar_sensor,
)

__all__ = [
    "Achado",
    "Analise",
    "AreaInteresse",
    "ClassificacaoSigilo",
    "CondicoesColeta",
    "Confianca",
    "Coordenada",
    "Credencial",
    "DominioAnalise",
    "Evidencia",
    "Fenomeno",
    "Gravidade",
    "Mudanca",
    "RecomendacaoSensor",
    "RegistroAuditoria",
    "RelatorioConformidade",
    "Sensor",
    "Severidade",
    "TrilhaAuditoria",
    "Urgencia",
    "Violacao",
    "avaliar",
    "avaliar_solicitacao",
    "carregar_system_prompt",
    "gerar_relatorio",
    "mascarar_identificadores",
    "recomendar_sensor",
    "restricoes_absolutas",
    "secoes",
]
