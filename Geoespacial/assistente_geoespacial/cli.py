"""Interface de linha de comando do assistente geoespacial."""

from __future__ import annotations

import argparse
import sys

from .auditoria import TrilhaAuditoria
from .conformidade import avaliar, avaliar_solicitacao
from .exemplos import SOLICITACAO_RECUSADA, cenario_subestacao, cenario_supressao_vegetal
from .prompt import carregar_system_prompt, restricoes_absolutas, secoes
from .relatorio import gerar_relatorio
from .sensores import CondicoesColeta, Fenomeno, Urgencia, recomendar_sensor

CENARIOS = {
    "subestacao": cenario_subestacao,
    "ambiental": cenario_supressao_vegetal,
}


def _imprimir_conformidade(relatorio, cabecalho: str) -> None:
    print(cabecalho)
    if not relatorio.ocorrencias:
        print("  Nenhuma ocorrência identificada.")
        return
    for ocorrencia in relatorio.ocorrencias:
        print(f"  {ocorrencia}")
        print(f"    Gravidade: {ocorrencia.gravidade}")
        print(f"    Remediação: {ocorrencia.remediacao}")


def comando_prompt(args: argparse.Namespace) -> int:
    if args.secoes:
        for titulo in secoes():
            print(f"- {titulo}")
        return 0
    print(carregar_system_prompt())
    return 0


def comando_restricoes(_: argparse.Namespace) -> int:
    for restricao in restricoes_absolutas():
        print(f"- {restricao}")
    return 0


def comando_triagem(args: argparse.Namespace) -> int:
    texto = args.texto or SOLICITACAO_RECUSADA
    relatorio = avaliar_solicitacao(texto)
    _imprimir_conformidade(relatorio, "Triagem da solicitação:")
    if not relatorio.aprovada:
        print("\nSolicitação recusada na recepção. Reformule conforme a remediação.")
        return 1
    print("\nSolicitação apta a seguir para delimitação da AOI.")
    return 0


def comando_demo(args: argparse.Namespace) -> int:
    analise = CENARIOS[args.cenario]()

    fenomeno = (
        Fenomeno.DEFORMACAO_ESTRUTURAL
        if args.cenario == "subestacao"
        else Fenomeno.VEGETACAO
    )
    condicoes = CondicoesColeta(
        cobertura_nuvens_pct=35.0 if args.cenario == "subestacao" else 10.0,
        urgencia=Urgencia.ALTA,
    )
    recomendacao = recomendar_sensor(fenomeno, condicoes)
    print("## Seleção de sensor")
    print(recomendacao.justificativa)
    for explicacao in recomendacao.explicacoes():
        print(f"- {explicacao}")
    print(f"- Revisita sugerida: a cada {recomendacao.revisita_dias} dia(s).")
    print()

    conformidade = avaliar(analise)
    print(gerar_relatorio(analise, conformidade))

    trilha = TrilhaAuditoria(sal="demo")
    trilha.registrar(
        acao="análise geoespacial",
        recurso=analise.aoi.nome,
        solicitante=analise.credencial.operador,
        justificativa=analise.objetivo,
        severidade=str(analise.severidade_maxima),
        revisor=analise.revisor_humano,
    )
    problemas = trilha.verificar_integridade()
    print("\n## Trilha de auditoria")
    print(f"Registros: {len(trilha.registros)}")
    print("Integridade: " + ("íntegra" if not problemas else "; ".join(problemas)))
    return 0


def comando_auditar(args: argparse.Namespace) -> int:
    trilha = TrilhaAuditoria.importar(args.arquivo)
    problemas = trilha.verificar_integridade()
    if problemas:
        print("Trilha comprometida:")
        for problema in problemas:
            print(f"- {problema}")
        return 1
    print(f"Trilha íntegra com {len(trilha.registros)} registro(s).")
    return 0


def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="assistente_geoespacial",
        description=(
            "Assistente de inteligência geoespacial para infraestrutura crítica, "
            "com guardrails éticos e de conformidade legal brasileira."
        ),
    )
    sub = parser.add_subparsers(dest="comando", required=True)

    p_prompt = sub.add_parser("prompt", help="exibe o system prompt canônico")
    p_prompt.add_argument(
        "--secoes", action="store_true", help="lista apenas os títulos das seções"
    )
    p_prompt.set_defaults(funcao=comando_prompt)

    p_restricoes = sub.add_parser("restricoes", help="lista as restrições absolutas")
    p_restricoes.set_defaults(funcao=comando_restricoes)

    p_triagem = sub.add_parser("triagem", help="avalia uma solicitação na recepção")
    p_triagem.add_argument("texto", nargs="?", help="texto da solicitação do operador")
    p_triagem.set_defaults(funcao=comando_triagem)

    p_demo = sub.add_parser("demo", help="executa o fluxo completo em um cenário")
    p_demo.add_argument("--cenario", choices=sorted(CENARIOS), default="subestacao")
    p_demo.set_defaults(funcao=comando_demo)

    p_auditar = sub.add_parser("auditar", help="verifica a integridade de uma trilha")
    p_auditar.add_argument("arquivo", help="arquivo JSONL exportado da trilha")
    p_auditar.set_defaults(funcao=comando_auditar)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = construir_parser().parse_args(argv)
    return args.funcao(args)


if __name__ == "__main__":
    sys.exit(main())
