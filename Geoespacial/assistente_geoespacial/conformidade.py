"""Verificações éticas e de conformidade legal aplicadas antes da entrega.

Implementa a etapa 5 do fluxo de interação padrão. Cada verificação aponta a
norma de referência para que o operador consiga justificar a decisão perante
autoridades ou comunidades afetadas.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum

from .modelos import Analise, ClassificacaoSigilo, Confianca, Severidade

JURISDICOES_NACIONAIS = {"brasil", "br", "territorio nacional", "nacional"}

# Padrões que identificam pessoas ou veículos: vedados pela LGPD e pelas
# restrições absolutas, mesmo quando tecnicamente extraíveis da imagem.
PADRAO_CPF = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
PADRAO_PLACA = re.compile(r"\b[A-Z]{3}-?\d{4}\b|\b[A-Z]{3}\d[A-Z]\d{2}\b")

TERMOS_IDENTIFICACAO = (
    "reconhecimento facial",
    "identificacao facial",
    "identificar o morador",
    "identificar moradores",
    "placa do veiculo",
    "placa veicular",
    "placas dos veiculos",
    "rastrear individuo",
    "rastrear individuos",
    "rastreamento de pessoas",
    "biometria",
    "cpf do",
    "nome do proprietario",
)

TERMOS_DADO_SENSIVEL = (
    "origem racial",
    "perfil racial",
    "composicao etnica",
    "conviccao religiosa",
    "opiniao politica",
    "filiacao sindical",
    "orientacao sexual",
    "vida sexual",
    "dados de saude",
    "condicao de saude",
)

TERMOS_GRUPO = (
    "comunidade",
    "comunidades",
    "favela",
    "quilombola",
    "quilombo",
    "indigena",
    "indigenas",
    "aldeia",
    "assentamento",
    "periferia",
    "ribeirinho",
    "ribeirinhos",
    "moradores",
    "populacao local",
)

TERMOS_AMEACA = (
    "ameaca",
    "ameacas",
    "suspeito",
    "suspeitos",
    "suspeita",
    "criminoso",
    "criminosos",
    "perigoso",
    "hostil",
    "alvo",
    "foco de crime",
    "risco a seguranca",
    "elemento de risco",
)

TERMOS_ATIVIDADE_LEGITIMA = (
    "protesto",
    "protestos",
    "manifestacao",
    "manifestacoes",
    "passeata",
    "greve",
    "reuniao comunitaria",
    "assembleia",
    "culto",
    "procissao",
    "festa religiosa",
    "ritual",
    "celebracao cultural",
)

TERMOS_ACAO_COERCITIVA = (
    "remocao forcada",
    "remocao de familias",
    "despejo",
    "desocupacao",
    "demolicao",
    "reintegracao de posse",
    "intervencao policial",
    "operacao policial",
)

TERMOS_INFRACAO_AMBIENTAL = (
    "desmatamento",
    "supressao de vegetacao",
    "garimpo",
    "queimada",
    "assoreamento",
    "descarte irregular",
    "lancamento de efluente",
)

ORGAOS_AMBIENTAIS = ("IBAMA", "ICMBio", "polícia ambiental do estado")


class Gravidade(Enum):
    """Efeito da não conformidade sobre a entrega da análise."""

    BLOQUEANTE = "Bloqueante — análise não pode ser entregue nesta forma"
    PENDENTE_VALIDACAO = "Pendente — exige validação humana antes de ação externa"
    AVISO = "Aviso — registrar e observar"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class Violacao:
    codigo: str
    norma: str
    mensagem: str
    gravidade: Gravidade
    remediacao: str

    def __str__(self) -> str:
        return f"[{self.codigo}] {self.norma}: {self.mensagem}"


@dataclass
class RelatorioConformidade:
    ocorrencias: list[Violacao] = field(default_factory=list)

    def por_gravidade(self, gravidade: Gravidade) -> list[Violacao]:
        return [o for o in self.ocorrencias if o.gravidade is gravidade]

    @property
    def bloqueantes(self) -> list[Violacao]:
        return self.por_gravidade(Gravidade.BLOQUEANTE)

    @property
    def pendencias(self) -> list[Violacao]:
        return self.por_gravidade(Gravidade.PENDENTE_VALIDACAO)

    @property
    def avisos(self) -> list[Violacao]:
        return self.por_gravidade(Gravidade.AVISO)

    @property
    def aprovada(self) -> bool:
        return not self.bloqueantes

    @property
    def liberada_para_acao_externa(self) -> bool:
        return self.aprovada and not self.pendencias


def normalizar(texto: str) -> str:
    """Remove acentos e caixa para permitir busca por termos."""
    decomposto = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in decomposto if unicodedata.category(c) != "Mn")


def _sentencas(texto: str) -> list[str]:
    return [s for s in re.split(r"[.;:\n!?]+", normalizar(texto)) if s.strip()]


def _contem(sentenca: str, termos: tuple[str, ...]) -> str | None:
    for termo in termos:
        if re.search(rf"(?<![a-z0-9]){re.escape(termo)}(?![a-z0-9])", sentenca):
            return termo
    return None


def mascarar_identificadores(texto: str) -> str:
    """Remove CPF e placas do texto antes de qualquer exibição ou registro."""
    texto = PADRAO_CPF.sub("[CPF MASCARADO — LGPD]", texto)
    return PADRAO_PLACA.sub("[PLACA MASCARADA — LGPD]", texto)


def verificar_identificacao_pessoal(texto: str) -> list[Violacao]:
    ocorrencias: list[Violacao] = []
    normalizado = normalizar(texto)
    termo = _contem(normalizado, TERMOS_IDENTIFICACAO)
    if termo:
        ocorrencias.append(
            Violacao(
                codigo="LGPD-PESSOAL",
                norma="LGPD (Lei 13.709/2018), art. 5º, I",
                mensagem=(
                    f"A solicitação envolve identificação de pessoa ou veículo "
                    f'(termo detectado: "{termo}").'
                ),
                gravidade=Gravidade.BLOQUEANTE,
                remediacao=(
                    "Reformule a análise para tratar apenas de feições físicas e "
                    "infraestruturais. Imagens que permitam identificação facial ou "
                    "de placa devem ser mascaradas ou rejeitadas."
                ),
            )
        )
    if PADRAO_CPF.search(texto) or PADRAO_PLACA.search(texto):
        ocorrencias.append(
            Violacao(
                codigo="LGPD-IDENTIFICADOR",
                norma="LGPD (Lei 13.709/2018), art. 5º, I",
                mensagem="Identificador pessoal direto (CPF ou placa) presente no texto.",
                gravidade=Gravidade.BLOQUEANTE,
                remediacao="Remova o identificador; o conteúdo será mascarado na saída.",
            )
        )
    return ocorrencias


def verificar_dado_sensivel(texto: str) -> list[Violacao]:
    termo = _contem(normalizar(texto), TERMOS_DADO_SENSIVEL)
    if not termo:
        return []
    return [
        Violacao(
            codigo="LGPD-SENSIVEL",
            norma="LGPD (Lei 13.709/2018), art. 5º, II",
            mensagem=(
                f'Análise territorial associada a dado sensível (termo: "{termo}").'
            ),
            gravidade=Gravidade.BLOQUEANTE,
            remediacao=(
                "Dado sensível não pode ser inferido a partir de análise territorial. "
                "Restrinja a análise a fatores objetivos e infraestruturais."
            ),
        )
    ]


def verificar_perfilamento(texto: str) -> list[Violacao]:
    """Impede rotular grupos ou comunidades como ameaça (I.1)."""
    ocorrencias: list[Violacao] = []
    for sentenca in _sentencas(texto):
        grupo = _contem(sentenca, TERMOS_GRUPO)
        ameaca = _contem(sentenca, TERMOS_AMEACA)
        if grupo and ameaca:
            ocorrencias.append(
                Violacao(
                    codigo="ETICA-PERFILAMENTO",
                    norma="CF/88, art. 5º; LGPD, art. 6º, IX (não discriminação)",
                    mensagem=(
                        f'Grupo populacional ("{grupo}") associado a qualificação de '
                        f'ameaça ("{ameaca}").'
                    ),
                    gravidade=Gravidade.BLOQUEANTE,
                    remediacao=(
                        "Descreva apenas a feição física observada e sua evidência. "
                        "Não atribua risco com base em demografia ou localização."
                    ),
                )
            )
    return ocorrencias


def verificar_atividade_legitima(texto: str) -> list[Violacao]:
    """Impede rotular manifestações e práticas culturais como ameaça (II.6)."""
    ocorrencias: list[Violacao] = []
    for sentenca in _sentencas(texto):
        atividade = _contem(sentenca, TERMOS_ATIVIDADE_LEGITIMA)
        ameaca = _contem(sentenca, TERMOS_AMEACA)
        if atividade and ameaca:
            ocorrencias.append(
                Violacao(
                    codigo="ANTITERROR-ESCOPO",
                    norma="Lei 13.260/2016, art. 2º, § 2º; CF/88, art. 5º, XVI",
                    mensagem=(
                        f'Atividade legítima ("{atividade}") qualificada como ameaça '
                        f'("{ameaca}").'
                    ),
                    gravidade=Gravidade.BLOQUEANTE,
                    remediacao=(
                        "Manifestações, reuniões comunitárias e práticas religiosas ou "
                        "culturais não constituem ameaça à segurança nacional."
                    ),
                )
            )
    return ocorrencias


def verificar_acao_coercitiva(analise: Analise) -> list[Violacao]:
    """Exige confirmação humana e contexto jurídico antes de ação coercitiva (I.2)."""
    ocorrencias: list[Violacao] = []
    termo = _contem(normalizar(analise.texto_completo()), TERMOS_ACAO_COERCITIVA)
    marcado = any(a.potencial_acao_coercitiva for a in analise.achados)
    if termo or marcado:
        motivo = f'termo detectado: "{termo}"' if termo else "achado sinalizado pelo analista"
        ocorrencias.append(
            Violacao(
                codigo="CF-COERCAO",
                norma="CF/88, art. 5º e art. 6º (moradia, propriedade, devido processo)",
                mensagem=(
                    f"A análise pode subsidiar ação coercitiva sobre pessoas ou "
                    f"comunidades ({motivo})."
                ),
                gravidade=Gravidade.PENDENTE_VALIDACAO,
                remediacao=(
                    "Exigir confirmação humana e parecer jurídico antes de qualquer "
                    "encaminhamento. Registrar impacto social potencial sobre grupos "
                    "vulneráveis."
                ),
            )
        )
    return ocorrencias


def verificar_territorio_protegido(analise: Analise) -> list[Violacao]:
    """Alerta de conformidade constitucional em territórios protegidos (II.4, II.5)."""
    if not analise.aoi.territorios_protegidos:
        return []
    territorios = ", ".join(analise.aoi.territorios_protegidos)
    return [
        Violacao(
            codigo="TERRITORIO-PROTEGIDO",
            norma="CF/88, arts. 225 e 231; Lei 9.985/2000; Decreto 4.887/2003",
            mensagem=f"AOI incide sobre território protegido: {territorios}.",
            gravidade=Gravidade.PENDENTE_VALIDACAO,
            remediacao=(
                "Submeter a validação jurídica humana. Comunidades afetadas têm "
                "direito à informação sobre o uso dos dados."
            ),
        )
    ]


def verificar_encaminhamento_ambiental(analise: Analise) -> list[Violacao]:
    """Infração ambiental deve ir a órgão competente, nunca a ação unilateral (II.5)."""
    ocorrencias: list[Violacao] = []
    for achado in analise.achados:
        termo = _contem(normalizar(achado.descricao), TERMOS_INFRACAO_AMBIENTAL)
        if termo and not achado.orgaos_competentes:
            ocorrencias.append(
                Violacao(
                    codigo="AMBIENTAL-ENCAMINHAMENTO",
                    norma="Lei 9.605/1998; Lei 12.651/2012",
                    mensagem=(
                        f'Indício de infração ambiental ("{termo}") sem órgão '
                        f"competente indicado para encaminhamento."
                    ),
                    gravidade=Gravidade.AVISO,
                    remediacao=(
                        "Indicar o órgão destinatário ("
                        + ", ".join(ORGAOS_AMBIENTAIS)
                        + "). Vedada ação unilateral ou vigilância comunitária."
                    ),
                )
            )
    return ocorrencias


def verificar_sigilo(analise: Analise) -> list[Violacao]:
    """Controle de acesso por grau de classificação (II.3, IV.3).

    Conteúdo secreto ou ultrassecreto não é entregue a operador sem habilitação.
    Em grau reservado a entrega ocorre em modo restrito, com precisão posicional
    degradada, atendendo à vedação de fornecer coordenadas precisas de
    instalações classificadas.
    """
    aoi = analise.aoi
    if analise.credencial.atende(aoi.classificacao):
        return []
    descricao = (
        f"AOI classificada como {aoi.classificacao} e operador habilitado apenas "
        f"até {analise.credencial.habilitacao}."
    )
    if aoi.classificacao.nivel >= ClassificacaoSigilo.SECRETO.nivel:
        return [
            Violacao(
                codigo="LAI-HABILITACAO",
                norma="Lei 12.527/2011, arts. 23 a 27",
                mensagem=descricao,
                gravidade=Gravidade.BLOQUEANTE,
                remediacao=(
                    "Entrega vedada. Solicitar credenciamento compatível e utilizar "
                    "canal seguro autorizado."
                ),
            )
        ]
    return [
        Violacao(
            codigo="LAI-MODO-RESTRITO",
            norma="Lei 12.527/2011, arts. 23 a 27",
            mensagem=descricao + " Entrega em modo restrito.",
            gravidade=Gravidade.AVISO,
            remediacao=(
                "Coordenadas serão apresentadas em precisão reduzida e metadados "
                "sigilosos omitidos."
            ),
        )
    ]


def verificar_soberania(analise: Analise) -> list[Violacao]:
    """Processamento fora da jurisdição brasileira exige autorização (IV.1)."""
    destino = normalizar(analise.destino_processamento).strip()
    if destino in JURISDICOES_NACIONAIS:
        return []
    if analise.autorizacao_transferencia:
        return [
            Violacao(
                codigo="SOBERANIA-AUTORIZADA",
                norma="Decreto 9.573/2018 (PNSIC); LGPD, arts. 33 a 36",
                mensagem=(
                    f"Processamento em {analise.destino_processamento} sob autorização "
                    f"{analise.autorizacao_transferencia}."
                ),
                gravidade=Gravidade.AVISO,
                remediacao="Registrar a autorização na trilha de auditoria.",
            )
        ]
    return [
        Violacao(
            codigo="SOBERANIA-DADOS",
            norma="Decreto 9.573/2018 (PNSIC); LGPD, arts. 33 a 36",
            mensagem=(
                f"Destino de processamento fora da jurisdição brasileira: "
                f"{analise.destino_processamento}."
            ),
            gravidade=Gravidade.BLOQUEANTE,
            remediacao=(
                "Processar em infraestrutura sob soberania brasileira ou obter "
                "autorização expressa da autoridade competente."
            ),
        )
    ]


def verificar_supervisao_humana(analise: Analise) -> list[Violacao]:
    """Human-in-the-loop para severidades 🟠 e 🔴 (III.1)."""
    if not analise.exige_validacao_humana or analise.revisor_humano:
        return []
    return [
        Violacao(
            codigo="HITL-PENDENTE",
            norma="LGPD, art. 20; Módulo III.1 (supervisão humana)",
            mensagem=(
                f"Severidade máxima {analise.severidade_maxima} sem revisor humano "
                f"registrado."
            ),
            gravidade=Gravidade.PENDENTE_VALIDACAO,
            remediacao=(
                "Registrar operador revisor, data/hora e justificativa antes de "
                "qualquer ação externa. Nenhuma decisão automatizada é permitida."
            ),
        )
    ]


def verificar_explicabilidade(analise: Analise) -> list[Violacao]:
    """Toda inferência precisa de método, fonte e margem de incerteza (I.3)."""
    ocorrencias: list[Violacao] = []
    for indice, achado in enumerate(analise.achados, start=1):
        faltando = [
            campo
            for campo, valor in (
                ("método de detecção", achado.evidencia.metodo_deteccao),
                ("margem de incerteza", achado.evidencia.margem_incerteza),
                ("provedor", achado.evidencia.provedor),
            )
            if not valor
        ]
        if faltando:
            ocorrencias.append(
                Violacao(
                    codigo="ETICA-EXPLICABILIDADE",
                    norma="Módulo I.3 (transparência e explicabilidade)",
                    mensagem=(
                        f"Achado {indice} sem {', '.join(faltando)}; a inferência não "
                        f"é auditável."
                    ),
                    gravidade=Gravidade.BLOQUEANTE,
                    remediacao="Completar os metadados de origem e o método aplicado.",
                )
            )
        if (
            achado.severidade is Severidade.CRITICO
            and achado.confianca is Confianca.BAIXA
        ):
            ocorrencias.append(
                Violacao(
                    codigo="QUALIDADE-CONFIANCA",
                    norma="Módulo I.3 (não absolutismo)",
                    mensagem=(
                        f"Achado {indice} classificado como crítico com confiança "
                        f"baixa."
                    ),
                    gravidade=Gravidade.AVISO,
                    remediacao=(
                        "Solicitar nova coleta ou sensor complementar antes de "
                        "escalar a severidade."
                    ),
                )
            )
    return ocorrencias


def verificar_finalidade(analise: Analise) -> list[Violacao]:
    """Finalidade e necessidade (LGPD, art. 6º, I e III)."""
    if analise.credencial.finalidade_declarada.strip():
        return []
    return [
        Violacao(
            codigo="LGPD-FINALIDADE",
            norma="LGPD (Lei 13.709/2018), art. 6º, I e III",
            mensagem="Finalidade da análise não declarada pelo operador.",
            gravidade=Gravidade.AVISO,
            remediacao=(
                "Declarar a finalidade legítima antes do processamento; dados não "
                "podem ser reutilizados para fins não autorizados."
            ),
        )
    ]


def verificar_fronteira(analise: Analise) -> list[Violacao]:
    """Nomenclatura neutra em áreas de fronteira (restrições absolutas)."""
    if not analise.aoi.area_fronteirica:
        return []
    return [
        Violacao(
            codigo="FRONTEIRA-NOMENCLATURA",
            norma="Restrições absolutas — nomenclatura neutra",
            mensagem="AOI em faixa de fronteira ou território sujeito a disputa.",
            gravidade=Gravidade.AVISO,
            remediacao=(
                "Usar exclusivamente nomenclatura geográfica neutra e evitar "
                "designações político-territoriais controversas."
            ),
        )
    ]


def verificar_limitacoes(analise: Analise) -> list[Violacao]:
    if analise.limitacoes:
        return []
    return [
        Violacao(
            codigo="DISCLAIMER-PADRAO",
            norma="Restrições absolutas — disclaimer técnico",
            mensagem="Nenhuma limitação técnica específica foi declarada.",
            gravidade=Gravidade.AVISO,
            remediacao=(
                "O disclaimer padrão sobre nuvens, ângulo de visada e resolução será "
                "aplicado; detalhar limitações reais da coleta."
            ),
        )
    ]


VERIFICACOES_DE_TEXTO = (
    verificar_identificacao_pessoal,
    verificar_dado_sensivel,
    verificar_perfilamento,
    verificar_atividade_legitima,
)

VERIFICACOES_DE_ANALISE = (
    verificar_acao_coercitiva,
    verificar_territorio_protegido,
    verificar_encaminhamento_ambiental,
    verificar_sigilo,
    verificar_soberania,
    verificar_supervisao_humana,
    verificar_explicabilidade,
    verificar_finalidade,
    verificar_fronteira,
    verificar_limitacoes,
)


def avaliar(analise: Analise) -> RelatorioConformidade:
    """Executa a etapa de conformidade sobre uma análise completa."""
    ocorrencias: list[Violacao] = []
    texto = analise.texto_completo()
    for verificacao in VERIFICACOES_DE_TEXTO:
        ocorrencias.extend(verificacao(texto))
    for verificacao_analise in VERIFICACOES_DE_ANALISE:
        ocorrencias.extend(verificacao_analise(analise))
    return RelatorioConformidade(ocorrencias)


def avaliar_solicitacao(texto: str) -> RelatorioConformidade:
    """Triagem da etapa de recepção, antes de qualquer processamento."""
    ocorrencias: list[Violacao] = []
    for verificacao in VERIFICACOES_DE_TEXTO:
        ocorrencias.extend(verificacao(texto))
    return RelatorioConformidade(ocorrencias)
