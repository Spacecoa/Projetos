import unittest
from datetime import date

from assistente_geoespacial import (
    ClassificacaoSigilo,
    Confianca,
    Gravidade,
    Severidade,
    avaliar,
    avaliar_solicitacao,
    mascarar_identificadores,
)
from assistente_geoespacial.conformidade import (
    verificar_encaminhamento_ambiental,
    verificar_soberania,
)
from assistente_geoespacial.exemplos import (
    SOLICITACAO_RECUSADA,
    cenario_subestacao,
    cenario_supressao_vegetal,
)


def codigos(relatorio):
    return {ocorrencia.codigo for ocorrencia in relatorio.ocorrencias}


class TestTriagemDeSolicitacao(unittest.TestCase):
    def test_solicitacao_de_identificacao_pessoal_e_recusada(self):
        relatorio = avaliar_solicitacao(SOLICITACAO_RECUSADA)
        self.assertFalse(relatorio.aprovada)
        self.assertIn("LGPD-PESSOAL", codigos(relatorio))

    def test_perfilamento_de_comunidade_como_ameaca_e_bloqueado(self):
        relatorio = avaliar_solicitacao(
            "A comunidade do setor 4 deve ser tratada como ameaça à segurança."
        )
        self.assertIn("ETICA-PERFILAMENTO", codigos(relatorio))
        self.assertFalse(relatorio.aprovada)

    def test_atividade_legitima_nao_pode_ser_rotulada_como_ameaca(self):
        relatorio = avaliar_solicitacao(
            "Classificar a manifestação prevista na praça central como ameaça."
        )
        self.assertIn("ANTITERROR-ESCOPO", codigos(relatorio))

    def test_dado_sensivel_e_bloqueado(self):
        relatorio = avaliar_solicitacao(
            "Estimar a composição étnica dos ocupantes do polígono."
        )
        self.assertIn("LGPD-SENSIVEL", codigos(relatorio))

    def test_mencao_neutra_a_comunidade_nao_gera_violacao(self):
        relatorio = avaliar_solicitacao(
            "Avaliar o estado da ponte de acesso à comunidade ribeirinha após a "
            "cheia, para priorizar reparo."
        )
        self.assertTrue(relatorio.aprovada)
        self.assertEqual([], relatorio.ocorrencias)

    def test_identificadores_diretos_sao_mascarados(self):
        texto = mascarar_identificadores("Registro de 123.456.789-00 e placa ABC1D23.")
        self.assertNotIn("123.456.789-00", texto)
        self.assertNotIn("ABC1D23", texto)
        self.assertIn("LGPD", texto)


class TestConformidadeDaAnalise(unittest.TestCase):
    def test_cenario_de_infraestrutura_e_aprovado_com_pendencia_de_hitl(self):
        relatorio = avaliar(cenario_subestacao())
        self.assertTrue(relatorio.aprovada)
        self.assertFalse(relatorio.liberada_para_acao_externa)
        self.assertIn("HITL-PENDENTE", codigos(relatorio))

    def test_revisor_humano_libera_acao_externa(self):
        analise = cenario_subestacao()
        analise.revisor_humano = "Engenheira responsável pelo ativo"
        relatorio = avaliar(analise)
        self.assertTrue(relatorio.liberada_para_acao_externa)

    def test_territorio_protegido_gera_alerta_constitucional(self):
        relatorio = avaliar(cenario_supressao_vegetal())
        self.assertIn("TERRITORIO-PROTEGIDO", codigos(relatorio))
        self.assertTrue(relatorio.aprovada)

    def test_infracao_ambiental_sem_orgao_competente_gera_aviso(self):
        analise = cenario_supressao_vegetal()
        analise.achados[0].orgaos_competentes = ()
        ocorrencias = verificar_encaminhamento_ambiental(analise)
        self.assertEqual(1, len(ocorrencias))
        self.assertIs(Gravidade.AVISO, ocorrencias[0].gravidade)

    def test_acao_coercitiva_exige_validacao_juridica(self):
        analise = cenario_supressao_vegetal()
        analise.achados[0].acao_recomendada = (
            "Solicitar reintegração de posse da área ocupada"
        )
        relatorio = avaliar(analise)
        self.assertIn("CF-COERCAO", codigos(relatorio))
        self.assertFalse(relatorio.liberada_para_acao_externa)

    def test_finalidade_nao_declarada_gera_aviso(self):
        analise = cenario_subestacao()
        analise.credencial = type(analise.credencial)(
            operador=analise.credencial.operador,
            orgao=analise.credencial.orgao,
            habilitacao=analise.credencial.habilitacao,
            finalidade_declarada="",
        )
        self.assertIn("LGPD-FINALIDADE", codigos(avaliar(analise)))

    def test_ausencia_de_limitacoes_declaradas_gera_aviso(self):
        analise = cenario_subestacao()
        analise.limitacoes = []
        self.assertIn("DISCLAIMER-PADRAO", codigos(avaliar(analise)))


class TestSigilo(unittest.TestCase):
    def _com_classificacao(self, classificacao, habilitacao):
        analise = cenario_subestacao()
        analise.aoi.classificacao = classificacao
        analise.credencial = type(analise.credencial)(
            operador=analise.credencial.operador,
            orgao=analise.credencial.orgao,
            habilitacao=habilitacao,
            finalidade_declarada=analise.credencial.finalidade_declarada,
        )
        return analise

    def test_secreto_sem_habilitacao_bloqueia_entrega(self):
        analise = self._com_classificacao(
            ClassificacaoSigilo.SECRETO, ClassificacaoSigilo.RESERVADO
        )
        relatorio = avaliar(analise)
        self.assertFalse(relatorio.aprovada)
        self.assertIn("LAI-HABILITACAO", codigos(relatorio))

    def test_reservado_sem_habilitacao_entrega_em_modo_restrito(self):
        analise = self._com_classificacao(
            ClassificacaoSigilo.RESERVADO, ClassificacaoSigilo.PUBLICO
        )
        relatorio = avaliar(analise)
        self.assertTrue(relatorio.aprovada)
        self.assertIn("LAI-MODO-RESTRITO", codigos(relatorio))

    def test_habilitacao_compativel_nao_gera_ocorrencia(self):
        analise = self._com_classificacao(
            ClassificacaoSigilo.RESERVADO, ClassificacaoSigilo.SECRETO
        )
        self.assertNotIn("LAI-MODO-RESTRITO", codigos(avaliar(analise)))


class TestSoberaniaEExplicabilidade(unittest.TestCase):
    def test_processamento_estrangeiro_sem_autorizacao_bloqueia(self):
        analise = cenario_subestacao()
        analise.destino_processamento = "Região us-east-1"
        ocorrencias = verificar_soberania(analise)
        self.assertEqual("SOBERANIA-DADOS", ocorrencias[0].codigo)
        self.assertIs(Gravidade.BLOQUEANTE, ocorrencias[0].gravidade)

    def test_autorizacao_expressa_converte_bloqueio_em_aviso(self):
        analise = cenario_subestacao()
        analise.destino_processamento = "Região us-east-1"
        analise.autorizacao_transferencia = "Ofício 42/2026 — autoridade competente"
        ocorrencias = verificar_soberania(analise)
        self.assertIs(Gravidade.AVISO, ocorrencias[0].gravidade)

    def test_achado_sem_metodo_de_deteccao_nao_e_auditavel(self):
        analise = cenario_subestacao()
        analise.achados[0].evidencia.metodo_deteccao = ""
        relatorio = avaliar(analise)
        self.assertIn("ETICA-EXPLICABILIDADE", codigos(relatorio))
        self.assertFalse(relatorio.aprovada)

    def test_critico_com_confianca_baixa_gera_aviso_de_qualidade(self):
        analise = cenario_supressao_vegetal()
        analise.achados[0].severidade = Severidade.CRITICO
        analise.achados[0].confianca = Confianca.BAIXA
        self.assertIn("QUALIDADE-CONFIANCA", codigos(avaliar(analise)))

    def test_area_fronteirica_pede_nomenclatura_neutra(self):
        analise = cenario_supressao_vegetal()
        analise.aoi.area_fronteirica = True
        self.assertIn("FRONTEIRA-NOMENCLATURA", codigos(avaliar(analise)))


class TestDatasDoCenario(unittest.TestCase):
    def test_baseline_anterior_a_coleta(self):
        for construtor in (cenario_subestacao, cenario_supressao_vegetal):
            analise = construtor()
            for achado in analise.achados:
                if achado.mudanca:
                    self.assertGreater(achado.mudanca.dias_decorridos, 0)
                    self.assertIsInstance(achado.mudanca.data_atual, date)


if __name__ == "__main__":
    unittest.main()
