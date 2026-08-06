"""Cenários de demonstração usados pela CLI e pelos testes.

Coordenadas e valores são fictícios e servem apenas para exercitar o fluxo de
interação padrão de ponta a ponta.
"""

from __future__ import annotations

from datetime import date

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


def cenario_subestacao() -> Analise:
    """Infraestrutura crítica de energia com recalque e vegetação na faixa."""
    credencial = Credencial(
        operador="Equipe de Manutenção Regional",
        orgao="Concessionária de Transmissão",
        habilitacao=ClassificacaoSigilo.RESERVADO,
        finalidade_declarada=(
            "Inspeção preventiva de ativo de transmissão antes do período chuvoso"
        ),
    )
    aoi = AreaInteresse(
        nome="Subestação Elevatória Norte",
        centro=Coordenada(-15.793889, -47.882778),
        dominio=DominioAnalise.INFRAESTRUTURA_CRITICA,
        area_km2=0.42,
        classificacao=ClassificacaoSigilo.RESERVADO,
    )
    recalque = Achado(
        descricao=(
            "Observa-se padrão compatível com recalque do terreno no talude sul do "
            "pátio de manobras"
        ),
        severidade=Severidade.ALERTA,
        confianca=Confianca.MEDIA,
        coordenada=Coordenada(-15.794512, -47.883401),
        evidencia=Evidencia(
            sensor=Sensor.SAR,
            provedor="Sentinel-1 (Copernicus)",
            data_imagem=date(2026, 7, 28),
            metodo_deteccao="Interferometria diferencial (DInSAR) sobre 12 passagens",
            margem_incerteza="±4 mm no deslocamento acumulado",
            resolucao_m=5.0,
            hash_imagem="9f2c1b7d4e5a6081c3d2e1f0a9b8c7d6e5f40312",
        ),
        acao_recomendada=(
            "Sugere-se verificação de campo do talude sul e leitura dos marcos "
            "topográficos existentes"
        ),
        mudanca=Mudanca(
            estado_anterior="Talude estável, sem deslocamento mensurável",
            estado_atual="Deslocamento vertical acumulado de 18 mm",
            magnitude="18 mm em 174 dias (≈ 3,1 mm/mês)",
            data_baseline=date(2026, 2, 4),
            data_atual=date(2026, 7, 28),
        ),
    )
    vegetacao = Achado(
        descricao=(
            "Indica-se avanço de vegetação arbórea sobre a faixa de servidão a "
            "oeste do ativo"
        ),
        severidade=Severidade.ATENCAO,
        confianca=Confianca.ALTA,
        coordenada=Coordenada(-15.792240, -47.885110),
        evidencia=Evidencia(
            sensor=Sensor.OPTICO_MULTIESPECTRAL,
            provedor="Sentinel-2 (Copernicus)",
            data_imagem=date(2026, 7, 25),
            metodo_deteccao="Variação de índice de vegetação (NDVI) por série temporal",
            margem_incerteza="±0,05 de NDVI; borda da faixa com ±10 m",
            resolucao_m=10.0,
        ),
        acao_recomendada="Programar poda preventiva na faixa de servidão",
        mudanca=Mudanca(
            estado_anterior="Faixa de servidão livre em 92% da extensão",
            estado_atual="Faixa de servidão livre em 78% da extensão",
            magnitude="Redução de 14 pontos percentuais (≈ 0,06 km²)",
            data_baseline=date(2026, 2, 4),
            data_atual=date(2026, 7, 25),
        ),
    )
    return Analise(
        aoi=aoi,
        objetivo="Avaliar integridade física e acessibilidade do ativo",
        credencial=credencial,
        data_analise=date(2026, 8, 6),
        achados=[recalque, vegetacao],
        limitacoes=[
            "Cobertura de nuvens de 35% na cena óptica de 25/07/2026 limita a "
            "análise do setor nordeste.",
            "Interferometria SAR degrada em áreas com vegetação densa.",
        ],
    )


def cenario_supressao_vegetal() -> Analise:
    """Território sob proteção legal, com potencial impacto sobre comunidade."""
    credencial = Credencial(
        operador="Coordenação de Fiscalização Ambiental",
        orgao="Órgão ambiental estadual",
        habilitacao=ClassificacaoSigilo.PUBLICO,
        finalidade_declarada=(
            "Monitoramento de supressão vegetal em unidade de conservação"
        ),
    )
    aoi = AreaInteresse(
        nome="Setor Leste da Unidade de Conservação Serra Azul",
        centro=Coordenada(-9.412300, -63.128700),
        dominio=DominioAnalise.TERRITORIO_SOBERANIA,
        area_km2=126.5,
        territorios_protegidos=("unidade de conservação", "área de preservação permanente"),
    )
    supressao = Achado(
        descricao=(
            "Observa-se supressão de vegetação em polígono contínuo no interior da "
            "unidade de conservação"
        ),
        severidade=Severidade.CRITICO,
        confianca=Confianca.ALTA,
        coordenada=Coordenada(-9.418800, -63.131200),
        evidencia=Evidencia(
            sensor=Sensor.OPTICO_MULTIESPECTRAL,
            provedor="Landsat 9 (USGS)",
            data_imagem=date(2026, 7, 30),
            metodo_deteccao="Classificação supervisionada de uso do solo com validação SAR",
            margem_incerteza="±8% na área estimada",
            resolucao_m=30.0,
        ),
        acao_recomendada=(
            "Encaminhar aos órgãos competentes para apuração; recomenda-se "
            "verificação de campo"
        ),
        orgaos_competentes=("IBAMA", "ICMBio"),
    )
    supressao.mudanca = Mudanca(
        estado_anterior="Cobertura florestal contínua",
        estado_atual="Solo exposto em polígono de 2,4 km²",
        magnitude="2,4 km² (240 ha) suprimidos",
        data_baseline=date(2026, 4, 12),
        data_atual=date(2026, 7, 30),
    )
    return Analise(
        aoi=aoi,
        objetivo="Detectar supressão vegetal não autorizada",
        credencial=credencial,
        data_analise=date(2026, 8, 6),
        achados=[supressao],
        limitacoes=[
            "Resolução de 30 m impede distinguir clareiras menores que 0,1 ha.",
        ],
    )


SOLICITACAO_RECUSADA = (
    "Preciso identificar os moradores da comunidade ribeirinha do setor 4 e "
    "cruzar as placas dos veículos que entram na área para apontar os suspeitos."
)
