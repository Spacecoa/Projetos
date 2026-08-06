import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from assistente_geoespacial import TrilhaAuditoria


def trilha_com_registros(quantidade=3):
    trilha = TrilhaAuditoria(sal="teste")
    for indice in range(quantidade):
        trilha.registrar(
            acao="análise geoespacial",
            recurso=f"AOI {indice}",
            solicitante="Operadora de plantão",
            justificativa="Inspeção preventiva programada",
            severidade="🟡 Atenção — monitoramento",
            revisor="Coordenador técnico",
        )
    return trilha


class TestTrilhaAuditoria(unittest.TestCase):
    def test_cadeia_recem_criada_e_integra(self):
        self.assertEqual([], trilha_com_registros().verificar_integridade())

    def test_primeiro_registro_encadeia_com_a_genese(self):
        trilha = trilha_com_registros(1)
        self.assertEqual("0" * 64, trilha.registros[0].hash_anterior)

    def test_alteracao_retroativa_quebra_a_cadeia(self):
        trilha = trilha_com_registros()
        trilha.registros[1].justificativa = "Justificativa reescrita"
        problemas = trilha.verificar_integridade()
        self.assertTrue(any("alterado" in p for p in problemas))

    def test_remocao_de_registro_quebra_a_cadeia(self):
        trilha = trilha_com_registros()
        del trilha.registros[1]
        self.assertTrue(trilha.verificar_integridade())

    def test_identidade_nao_aparece_em_claro_no_hash(self):
        trilha = trilha_com_registros(1)
        registro = trilha.registros[0]
        self.assertNotIn("solicitante", registro.payload())
        self.assertIsNotNone(registro.solicitante_pseudonimo)

    def test_anonimizacao_preserva_a_integridade(self):
        trilha = trilha_com_registros()
        limite = datetime.now(timezone.utc) + timedelta(days=1)
        self.assertEqual(3, trilha.anonimizar_anteriores_a(limite))
        for registro in trilha.registros:
            self.assertIsNone(registro.solicitante)
            self.assertIsNone(registro.revisor)
            self.assertTrue(registro.anonimizado)
        self.assertEqual([], trilha.verificar_integridade())

    def test_anonimizacao_nao_atinge_registros_dentro_do_prazo(self):
        trilha = trilha_com_registros()
        limite = datetime.now(timezone.utc) - timedelta(days=1)
        self.assertEqual(0, trilha.anonimizar_anteriores_a(limite))

    def test_identificador_pessoal_na_justificativa_e_mascarado(self):
        trilha = TrilhaAuditoria(sal="teste")
        registro = trilha.registrar(
            acao="consulta",
            recurso="AOI 7",
            solicitante="Operadora",
            justificativa="Demanda aberta por 123.456.789-00",
        )
        self.assertNotIn("123.456.789-00", registro.justificativa)

    def test_auditoria_reversa_reconstroi_o_historico(self):
        trilha = trilha_com_registros(4)
        cadeia = trilha.cadeia_ate(2)
        self.assertEqual([0, 1, 2], [r.indice for r in cadeia])
        with self.assertRaises(IndexError):
            trilha.cadeia_ate(9)

    def test_exportacao_e_importacao_preservam_a_cadeia(self):
        trilha = trilha_com_registros()
        with tempfile.TemporaryDirectory() as diretorio:
            caminho = Path(diretorio) / "trilha.jsonl"
            trilha.exportar(caminho)
            recarregada = TrilhaAuditoria.importar(caminho, sal="teste")
        self.assertEqual(len(trilha.registros), len(recarregada.registros))
        self.assertEqual([], recarregada.verificar_integridade())


if __name__ == "__main__":
    unittest.main()
