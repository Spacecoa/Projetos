import unittest

from assistente_geoespacial import (
    Confianca,
    Coordenada,
    Severidade,
    carregar_system_prompt,
    restricoes_absolutas,
    secoes,
)
from assistente_geoespacial.exemplos import cenario_subestacao


class TestModelos(unittest.TestCase):
    def test_coordenada_fora_do_intervalo(self):
        with self.assertRaises(ValueError):
            Coordenada(latitude=-95.0, longitude=0.0)
        with self.assertRaises(ValueError):
            Coordenada(latitude=0.0, longitude=200.0)

    def test_coordenada_em_graus_decimais(self):
        self.assertEqual("-15.793889, -47.882778", str(Coordenada(-15.793889, -47.882778)))

    def test_degradacao_reduz_precisao(self):
        degradada = Coordenada(-15.793889, -47.882778).degradar(casas=1)
        self.assertEqual("-15.8, -47.9", degradada.formatar(casas=1))

    def test_severidades_altas_exigem_validacao_humana(self):
        self.assertFalse(Severidade.NORMAL.exige_validacao_humana)
        self.assertFalse(Severidade.ATENCAO.exige_validacao_humana)
        self.assertTrue(Severidade.ALERTA.exige_validacao_humana)
        self.assertTrue(Severidade.CRITICO.exige_validacao_humana)

    def test_analise_agrega_severidade_e_confianca(self):
        analise = cenario_subestacao()
        self.assertIs(Severidade.ALERTA, analise.severidade_maxima)
        self.assertIs(Confianca.MEDIA, analise.confianca_minima)
        self.assertTrue(analise.exige_validacao_humana)

    def test_conversao_de_area_para_hectares(self):
        self.assertAlmostEqual(42.0, cenario_subestacao().aoi.area_hectares)

    def test_sensores_utilizados_sem_repeticao(self):
        sensores = cenario_subestacao().sensores_utilizados
        self.assertEqual(len(sensores), len(set(sensores)))


class TestSystemPrompt(unittest.TestCase):
    def test_prompt_carregado(self):
        self.assertIn("inteligência geoespacial", carregar_system_prompt())

    def test_secoes_esperadas(self):
        titulos = secoes()
        for titulo in (
            "IDENTIDADE E PROPÓSITO",
            "MÓDULO I — ÉTICA E DIREITOS HUMANOS",
            "MÓDULO II — CONFORMIDADE LEGAL BRASILEIRA",
            "MÓDULO III — GOVERNANÇA E SUPERVISÃO HUMANA",
            "MÓDULO IV — SEGURANÇA DA INFORMAÇÃO E CIBERSEGURANÇA",
            "FLUXO DE INTERAÇÃO PADRÃO",
            "RESTRIÇÕES ABSOLUTAS",
        ):
            self.assertIn(titulo, titulos)

    def test_restricoes_absolutas_completas(self):
        restricoes = restricoes_absolutas()
        self.assertEqual(7, len(restricoes))
        self.assertTrue(restricoes[0].startswith("NUNCA forneça coordenadas precisas"))
        self.assertFalse(any(r.startswith("-") for r in restricoes))


if __name__ == "__main__":
    unittest.main()
