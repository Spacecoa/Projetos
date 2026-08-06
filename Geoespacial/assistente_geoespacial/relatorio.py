"""Formatação da resposta ao operador.

Segue as regras de comunicação do system prompt: português, graus decimais,
datas em DD/MM/AAAA, tabelas markdown para comparação temporal e disclaimer
técnico obrigatório.
"""

from __future__ import annotations

from .conformidade import (
    Gravidade,
    RelatorioConformidade,
    avaliar,
    mascarar_identificadores,
)
from .modelos import FORMATO_DATA, Analise, Severidade

DISCLAIMER_PADRAO = (
    "Resultados derivados de sensoriamento remoto estão sujeitos a cobertura de "
    "nuvens, ângulo de visada, sombreamento e limite de resolução do sensor. "
    "Sugere-se verificação de campo antes de qualquer decisão."
)

RESSALVA_APOIO = (
    "Esta análise é apoio à decisão e não substitui engenheiros, juristas, "
    "analistas de inteligência ou gestores territoriais. A responsabilidade legal "
    "permanece com a instituição operadora."
)

ICONES_GRAVIDADE = {
    Gravidade.BLOQUEANTE: "⛔",
    Gravidade.PENDENTE_VALIDACAO: "⏳",
    Gravidade.AVISO: "ℹ️",
}


def _numero(valor: float) -> str:
    return f"{valor:g}".replace(".", ",")


def _formatar_area(analise: Analise) -> str:
    if analise.aoi.area_km2 is None:
        return "área não delimitada"
    return (
        f"{_numero(analise.aoi.area_km2)} km² "
        f"({_numero(analise.aoi.area_hectares)} ha)"
    )


def _status(analise: Analise) -> str:
    total = len(analise.achados)
    if total == 0:
        return "Sem anomalias observadas em relação à baseline."
    criticos = sum(1 for a in analise.achados if a.severidade is Severidade.CRITICO)
    alertas = sum(1 for a in analise.achados if a.severidade is Severidade.ALERTA)
    partes = [f"{total} achado(s)"]
    if criticos:
        partes.append(f"{criticos} crítico(s)")
    if alertas:
        partes.append(f"{alertas} em alerta")
    return "; ".join(partes) + "."


def _acao_principal(analise: Analise) -> str:
    if not analise.achados:
        return "Manter o monitoramento na cadência atual."
    prioritario = max(analise.achados, key=lambda a: a.severidade.nivel)
    return prioritario.acao_recomendada


def _proximo_passo(analise: Analise, conformidade: RelatorioConformidade) -> str:
    if conformidade.bloqueantes:
        return (
            "Resolver as não conformidades bloqueantes antes de reprocessar a "
            "análise."
        )
    if conformidade.pendencias:
        return (
            "Designar operador revisor para validar os achados; nenhuma ação "
            "externa deve ser iniciada antes disso."
        )
    if analise.severidade_maxima is Severidade.ALERTA:
        return "Programar verificação de campo na coordenada de maior severidade."
    if analise.severidade_maxima is Severidade.ATENCAO:
        return "Agendar nova coleta para confirmar a tendência observada."
    return "Nenhuma ação imediata; manter a rotina de revisita."


def _tabela_mudanca(achado) -> list[str]:
    mudanca = achado.mudanca
    return [
        "",
        "| Momento | Data | Estado observado |",
        "| --- | --- | --- |",
        f"| Baseline | {mudanca.data_baseline.strftime(FORMATO_DATA)} | "
        f"{mudanca.estado_anterior} |",
        f"| Atual | {mudanca.data_atual.strftime(FORMATO_DATA)} | "
        f"{mudanca.estado_atual} |",
        "",
        f"Magnitude: {mudanca.magnitude}. Tempo decorrido: "
        f"{mudanca.dias_decorridos} dia(s).",
    ]


def _bloco_conformidade(conformidade: RelatorioConformidade) -> list[str]:
    linhas = ["## Conformidade"]
    if not conformidade.ocorrencias:
        linhas.append("Nenhuma ocorrência ética ou legal identificada.")
        return linhas
    for gravidade in Gravidade:
        ocorrencias = conformidade.por_gravidade(gravidade)
        if not ocorrencias:
            continue
        linhas.append("")
        linhas.append(f"**{ICONES_GRAVIDADE[gravidade]} {gravidade}**")
        for ocorrencia in ocorrencias:
            linhas.append(f"- {ocorrencia}")
            linhas.append(f"  - Remediação: {ocorrencia.remediacao}")
    return linhas


def _bloco_supervisao(analise: Analise, conformidade: RelatorioConformidade) -> list[str]:
    linhas = ["## Supervisão humana"]
    if analise.revisor_humano:
        linhas.append(
            f"Revisado por {analise.revisor_humano} em "
            f"{analise.data_analise.strftime(FORMATO_DATA)}."
        )
    elif analise.exige_validacao_humana:
        linhas.append(
            "⏳ Pendente. Severidade 🟠 ou 🔴 exige validação por operador humano "
            "antes de qualquer ação externa."
        )
    else:
        linhas.append("Não exigida para a severidade observada; registro mantido em log.")
    if not conformidade.liberada_para_acao_externa:
        linhas.append("Ação externa vedada até a conclusão da validação.")
    return linhas


def _bloco_limitacoes(analise: Analise) -> list[str]:
    linhas = ["## Limitações técnicas", DISCLAIMER_PADRAO]
    for limitacao in analise.limitacoes:
        linhas.append(f"- {limitacao}")
    linhas.append("")
    linhas.append(RESSALVA_APOIO)
    return linhas


def _relatorio_bloqueado(
    analise: Analise, conformidade: RelatorioConformidade
) -> str:
    linhas = [
        f"# ⛔ ENTREGA BLOQUEADA — {analise.aoi.nome}",
        "",
        "A análise não pode ser entregue nesta forma. Os achados, coordenadas e "
        "dados de origem foram retidos.",
        "",
    ]
    linhas.extend(_bloco_conformidade(conformidade))
    linhas.extend(
        [
            "",
            "## Próximo passo",
            _proximo_passo(analise, conformidade),
            "",
            RESSALVA_APOIO,
        ]
    )
    return "\n".join(linhas)


def gerar_relatorio(
    analise: Analise, conformidade: RelatorioConformidade | None = None
) -> str:
    """Produz o relatório final, já submetido à etapa de conformidade."""
    conformidade = conformidade or avaliar(analise)
    if not conformidade.aprovada:
        return _relatorio_bloqueado(analise, conformidade)

    credenciado = analise.credencial.atende(analise.aoi.classificacao)
    centro = (
        analise.aoi.centro.formatar()
        if credenciado
        else analise.aoi.centro.degradar().formatar(casas=1)
    )

    linhas = [
        f"# {analise.aoi.nome}",
        "",
        f"- **ATIVO / TERRITÓRIO**: {analise.aoi.nome} — {analise.aoi.dominio} — "
        f"centro {centro} — {_formatar_area(analise)}",
        f"- **STATUS**: {_status(analise)}",
        f"- **RISCO**: {analise.severidade_maxima} · confiança "
        f"{analise.confianca_minima}",
        f"- **AÇÃO RECOMENDADA**: {_acao_principal(analise)}",
        "",
        f"Objetivo declarado: {analise.objetivo}. Análise de "
        f"{analise.data_analise.strftime(FORMATO_DATA)}, solicitada por "
        f"{analise.credencial.operador} ({analise.credencial.orgao}).",
    ]

    if analise.aoi.territorios_protegidos:
        linhas.extend(
            [
                "",
                "⚠️ **Alerta de conformidade constitucional**: a AOI incide sobre "
                + ", ".join(analise.aoi.territorios_protegidos)
                + ". Exige validação jurídica humana.",
            ]
        )

    if analise.achados:
        linhas.extend(["", "## Achados"])
    for indice, achado in enumerate(analise.achados, start=1):
        coordenada = (
            achado.coordenada.formatar()
            if credenciado
            else achado.coordenada.degradar().formatar(casas=1)
        )
        linhas.extend(
            [
                "",
                f"### {indice}. {mascarar_identificadores(achado.descricao)}",
                f"- Severidade: {achado.severidade} · Confiança: {achado.confianca}",
                f"- Coordenada: {coordenada}",
                f"- Evidência: {achado.evidencia.descrever()}",
                f"- Ação recomendada: {achado.acao_recomendada}",
            ]
        )
        if achado.orgaos_competentes:
            linhas.append(
                "- Encaminhar a: " + ", ".join(achado.orgaos_competentes)
            )
        if achado.mudanca:
            linhas.extend(_tabela_mudanca(achado))

    linhas.append("")
    linhas.extend(_bloco_conformidade(conformidade))
    linhas.append("")
    linhas.extend(_bloco_supervisao(analise, conformidade))
    linhas.append("")
    linhas.extend(_bloco_limitacoes(analise))
    linhas.extend(["", "## Próximo passo", _proximo_passo(analise, conformidade)])

    if not credenciado:
        linhas.extend(
            [
                "",
                "🔒 Coordenadas apresentadas em precisão reduzida: o operador não "
                "possui habilitação compatível com a classificação da AOI.",
            ]
        )
    return "\n".join(linhas)
