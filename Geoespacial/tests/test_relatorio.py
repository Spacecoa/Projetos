import unittest

from assistente_geoespacial import ClassificacaoSigilo, Credencial, gerar_relatorio
from assistente_geoespacial.exemplos import cenario_subestacao, cenario_supressao_vegetal
from assistente_geoespacial.relatorio import DISCLAIMER_PADRAO


class TestFormatoDoRelatorio(unittest.TestCase):
    def setUp(self):
        self.texto = gerar_relatorio(cenario_subestacao())

    def test_estrutura_ativo_status_risco_acao(self):
        for rotulo in ("ATIVO / TERRITÓRIO", "STATUS", "RISCO", "AÇÃO RECOMENDADA"):
            self.assertIn(f"**{rotulo}**", self.texto)

    def test_disclaimer_tecnico_sempre_presente(self):
        self.assertIn(DISCLAIMER_PADRAO, self.texto)

    def test_datas_em_formato_brasileiro(self):
        self.assertIn("28/07/2026", self.texto)
        self.assertNotIn("2026-07-28", self.texto)

    def test_tabela_de_comparacao_temporal(self):
        self.assertIn("| Momento | Data | Estado observado |", self.texto)
        self.assertIn("Tempo decorrido:", self.texto)

    def test_severidade_e_confianca_visiveis(self):
        self.assertIn("🟠", self.texto)
        self.assertIn("confiança Média", self.texto)

    def test_pendencia_de_supervisao_humana_e_explicita(self):
        self.assertIn("## Supervisão humana", self.texto)
        self.assertIn("Ação externa vedada", self.texto)

    def test_area_em_km2_e_hectares(self):
        self.assertIn("0,42 km² (42 ha)", self.texto)

    def test_proximo_passo_sugerido(self):
        self.assertIn("## Próximo passo", self.texto)


class TestRelatorioComRestricoes(unittest.TestCase):
    def test_territorio_protegido_exibe_alerta_constitucional(self):
        texto = gerar_relatorio(cenario_supressao_vegetal())
        self.assertIn("Alerta de conformidade constitucional", texto)
        self.assertIn("IBAMA", texto)

    def test_operador_sem_habilitacao_recebe_coordenada_degradada(self):
        analise = cenario_subestacao()
        analise.credencial = Credencial(
            operador="Analista externo",
            orgao="Parceiro institucional",
            habilitacao=ClassificacaoSigilo.PUBLICO,
            finalidade_declarada="Apoio a estudo de vulnerabilidade",
        )
        texto = gerar_relatorio(analise)
        self.assertNotIn("-15.793889", texto)
        self.assertIn("-15.8, -47.9", texto)
        self.assertIn("precisão reduzida", texto)

    def test_violacao_bloqueante_retem_os_achados(self):
        analise = cenario_subestacao()
        analise.destino_processamento = "Região eu-west-1"
        texto = gerar_relatorio(analise)
        self.assertIn("ENTREGA BLOQUEADA", texto)
        self.assertNotIn("-15.794512", texto)
        self.assertNotIn("## Achados", texto)
        self.assertIn("SOBERANIA-DADOS", texto)

    def test_revisor_registrado_aparece_no_relatorio(self):
        analise = cenario_subestacao()
        analise.revisor_humano = "Engenheira responsável pelo ativo"
        texto = gerar_relatorio(analise)
        self.assertIn("Revisado por Engenheira responsável pelo ativo", texto)
        self.assertNotIn("Ação externa vedada", texto)


if __name__ == "__main__":
    unittest.main()
