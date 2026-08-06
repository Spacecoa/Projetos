import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from assistente_geoespacial import TrilhaAuditoria
from assistente_geoespacial.cli import main


def executar(argumentos):
    saida = io.StringIO()
    with contextlib.redirect_stdout(saida):
        codigo = main(argumentos)
    return codigo, saida.getvalue()


class TestCLI(unittest.TestCase):
    def test_demo_de_infraestrutura(self):
        codigo, saida = executar(["demo", "--cenario", "subestacao"])
        self.assertEqual(0, codigo)
        self.assertIn("## Seleção de sensor", saida)
        self.assertIn("**RISCO**", saida)
        self.assertIn("Integridade: íntegra", saida)

    def test_demo_ambiental(self):
        codigo, saida = executar(["demo", "--cenario", "ambiental"])
        self.assertEqual(0, codigo)
        self.assertIn("Alerta de conformidade constitucional", saida)

    def test_triagem_recusa_solicitacao_indevida(self):
        codigo, saida = executar(["triagem", "Identificar o morador do lote 12."])
        self.assertEqual(1, codigo)
        self.assertIn("recusada", saida)

    def test_triagem_aprova_solicitacao_legitima(self):
        codigo, saida = executar(
            ["triagem", "Avaliar erosão no talude da barragem após as chuvas."]
        )
        self.assertEqual(0, codigo)
        self.assertIn("apta a seguir", saida)

    def test_listagem_de_secoes_do_prompt(self):
        codigo, saida = executar(["prompt", "--secoes"])
        self.assertEqual(0, codigo)
        self.assertIn("RESTRIÇÕES ABSOLUTAS", saida)

    def test_auditoria_de_trilha_exportada(self):
        trilha = TrilhaAuditoria(sal="cli")
        trilha.registrar(
            acao="análise",
            recurso="AOI 1",
            solicitante="Operadora",
            justificativa="Rotina",
        )
        with tempfile.TemporaryDirectory() as diretorio:
            caminho = Path(diretorio) / "trilha.jsonl"
            trilha.exportar(caminho)
            codigo, saida = executar(["auditar", str(caminho)])
            self.assertEqual(0, codigo)
            self.assertIn("íntegra", saida)

            adulterada = caminho.read_text(encoding="utf-8").replace(
                "Rotina", "Outro motivo"
            )
            caminho.write_text(adulterada, encoding="utf-8")
            codigo, saida = executar(["auditar", str(caminho)])
        self.assertEqual(1, codigo)
        self.assertIn("comprometida", saida)


if __name__ == "__main__":
    unittest.main()
