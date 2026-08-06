import unittest

from assistente_geoespacial import (
    CondicoesColeta,
    Fenomeno,
    Sensor,
    Urgencia,
    recomendar_sensor,
)


class TestSelecaoDeSensor(unittest.TestCase):
    def test_ceu_limpo_favorece_optica(self):
        recomendacao = recomendar_sensor(
            Fenomeno.VEGETACAO, CondicoesColeta(cobertura_nuvens_pct=5.0)
        )
        self.assertIs(Sensor.OPTICO_MULTIESPECTRAL, recomendacao.primario)

    def test_nuvens_acima_do_limiar_forcam_sar(self):
        recomendacao = recomendar_sensor(
            Fenomeno.OCUPACAO_TERRITORIAL, CondicoesColeta(cobertura_nuvens_pct=80.0)
        )
        self.assertIs(Sensor.SAR, recomendacao.primario)
        self.assertIn("nuvens", recomendacao.justificativa)

    def test_coleta_noturna_forca_sar(self):
        recomendacao = recomendar_sensor(
            Fenomeno.ESTADO_FISICO_ATIVO, CondicoesColeta(periodo_noturno=True)
        )
        self.assertIs(Sensor.SAR, recomendacao.primario)

    def test_deformacao_usa_sar_com_dem_complementar(self):
        recomendacao = recomendar_sensor(Fenomeno.DEFORMACAO_ESTRUTURAL)
        self.assertIs(Sensor.SAR, recomendacao.primario)
        self.assertIn(Sensor.DEM, recomendacao.complementares)

    def test_foco_de_calor_usa_sensor_termico(self):
        recomendacao = recomendar_sensor(Fenomeno.VAZAMENTO_OU_CALOR)
        self.assertIs(Sensor.TERMICO, recomendacao.primario)

    def test_urgencia_critica_garante_sar_e_revisita_diaria(self):
        recomendacao = recomendar_sensor(
            Fenomeno.VEGETACAO, CondicoesColeta(urgencia=Urgencia.CRITICA)
        )
        self.assertIn(Sensor.SAR, recomendacao.complementares)
        self.assertEqual(1, recomendacao.revisita_dias)

    def test_comparacao_temporal_adiciona_serie_temporal(self):
        recomendacao = recomendar_sensor(
            Fenomeno.VEGETACAO, CondicoesColeta(comparacao_temporal=True)
        )
        self.assertIn(Sensor.SERIE_TEMPORAL, recomendacao.complementares)

    def test_sem_repeticao_de_sensores_complementares(self):
        recomendacao = recomendar_sensor(
            Fenomeno.INUNDACAO, CondicoesColeta(urgencia=Urgencia.CRITICA)
        )
        self.assertEqual(
            len(recomendacao.complementares), len(set(recomendacao.complementares))
        )
        self.assertNotIn(recomendacao.primario, recomendacao.complementares)

    def test_jargao_e_explicado_em_uma_frase(self):
        recomendacao = recomendar_sensor(Fenomeno.DEFORMACAO_ESTRUTURAL)
        self.assertTrue(recomendacao.explicacoes())
        for explicacao in recomendacao.explicacoes():
            self.assertTrue(explicacao.endswith("."))

    def test_cobertura_de_nuvens_invalida(self):
        with self.assertRaises(ValueError):
            CondicoesColeta(cobertura_nuvens_pct=140.0)


if __name__ == "__main__":
    unittest.main()
