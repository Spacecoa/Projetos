"""Testes de classificação de intenção, extração de entidades e sentimento."""

from __future__ import annotations

import pytest

from app.services.nlp_utils import (
    analyze_sentiment,
    classify_intent,
    detect_language,
    extract_entities,
    is_negative,
    needs_human_escalation,
)
from app.utils.constants import Intent, Language

pytestmark = pytest.mark.unit


class TestClassifyIntent:
    """Classificação determinística de intenção."""

    @pytest.mark.parametrize(
        ("mensagem", "esperado"),
        [
            ("quero comprar uma camiseta", Intent.COMPRAR),
            ("quanto custa esse tênis?", Intent.COMPRAR),
            ("vocês têm no tamanho M?", Intent.COMPRAR),
            ("vou levar 2 unidades", Intent.COMPRAR),
            ("estou procurando uma calça jeans", Intent.COMPRAR),
            ("oi, bom dia", Intent.SAUDACAO),
            ("olá!", Intent.SAUDACAO),
            ("tchau, obrigado", Intent.DESPEDIDA),
            ("era só isso mesmo", Intent.DESPEDIDA),
            ("onde está meu pedido?", Intent.RASTREIO),
            ("qual o código de rastreio?", Intent.RASTREIO),
            ("quero trocar o produto", Intent.TROCA),
            ("o tamanho errado, quero devolver", Intent.TROCA),
            ("quero cancelar o pedido", Intent.CANCELAR),
            ("desisti da compra", Intent.CANCELAR),
            ("o produto veio com defeito", Intent.RECLAMACAO),
            ("isso é um absurdo, péssimo atendimento", Intent.RECLAMACAO),
            ("quero falar com um atendente", Intent.HUMANO),
            ("/humano", Intent.HUMANO),
            ("como funciona o parcelamento?", Intent.DUVIDA),
        ],
    )
    def test_classificacao(self, mensagem: str, esperado: Intent) -> None:
        assert classify_intent(mensagem) is esperado

    def test_mensagem_vazia_retorna_outro(self) -> None:
        assert classify_intent("") is Intent.OUTRO
        assert classify_intent("   ") is Intent.OUTRO

    def test_texto_irreconhecivel_retorna_outro(self) -> None:
        assert classify_intent("xyzabc qwerty 123") is Intent.OUTRO

    def test_comando_humano_tem_prioridade_absoluta(self) -> None:
        """O comando explícito vence qualquer outro sinal na mensagem."""
        assert classify_intent("quero comprar mas /humano por favor") is Intent.HUMANO

    def test_ignora_acentos_e_caixa(self) -> None:
        assert classify_intent("QUERO COMPRAR UMA CAMISETA") is Intent.COMPRAR
        assert classify_intent("Reclamação sobre o produto") is Intent.RECLAMACAO


class TestEscalationDetection:
    """Detecção de gatilhos de escalonamento para humano."""

    @pytest.mark.parametrize(
        "mensagem",
        [
            "/humano",
            "quero falar com gente",
            "isso é uma reclamação séria",
            "o produto veio com defeito",
            "vou acionar o procon",
            "isso é um golpe",
        ],
    )
    def test_detecta_escalonamento(self, mensagem: str) -> None:
        assert needs_human_escalation(mensagem) is True

    @pytest.mark.parametrize(
        "mensagem",
        ["quero comprar uma camiseta", "qual o prazo de entrega?", "oi tudo bem"],
    )
    def test_nao_escala_conversa_normal(self, mensagem: str) -> None:
        assert needs_human_escalation(mensagem) is False


class TestExtractEntities:
    """Extração de CEP, CPF, e-mail, telefone, quantidade, cor e tamanho."""

    def test_extrai_cep_com_e_sem_mascara(self) -> None:
        assert extract_entities("meu cep é 01310-100").cep == "01310100"
        assert extract_entities("cep 04567890").cep == "04567890"

    def test_extrai_cpf_valido(self) -> None:
        assert extract_entities("meu cpf é 529.982.247-25").cpf == "52998224725"

    def test_descarta_cpf_invalido(self) -> None:
        assert extract_entities("cpf 111.111.111-11").cpf is None

    def test_extrai_email(self) -> None:
        entities = extract_entities("meu email é maria.silva@example.com")
        assert entities.email == "maria.silva@example.com"

    def test_extrai_telefone_normalizado(self) -> None:
        entities = extract_entities("meu whatsapp é (11) 99999-8888")
        assert entities.phone == "5511999998888"

    @pytest.mark.parametrize(
        ("mensagem", "esperado"),
        [
            ("quero 3 unidades", 3),
            ("vou levar 2", 2),
            ("me manda 5 peças", 5),
            ("quero duas", 2),
        ],
    )
    def test_extrai_quantidade(self, mensagem: str, esperado: int) -> None:
        assert extract_entities(mensagem).quantity == esperado

    @pytest.mark.parametrize(
        ("mensagem", "esperado"),
        [
            ("quero a camiseta preta", "preto"),
            ("tem na cor azul?", "azul"),
            ("gostei da branca", "branco"),
            ("quero duas camisetas pretas", "preto"),
        ],
    )
    def test_extrai_cor(self, mensagem: str, esperado: str) -> None:
        assert extract_entities(mensagem).color == esperado

    @pytest.mark.parametrize(
        ("mensagem", "esperado"),
        [
            ("tamanho M", "M"),
            ("tam GG", "GG"),
            ("número 40", "40"),
        ],
    )
    def test_extrai_tamanho(self, mensagem: str, esperado: str) -> None:
        assert extract_entities(mensagem).size == esperado

    def test_extrai_termos_de_produto_sem_stopwords(self) -> None:
        entities = extract_entities("eu quero uma camiseta de algodão preta")

        assert "camiseta" in entities.product_terms
        assert "quero" not in entities.product_terms
        assert "uma" not in entities.product_terms

    def test_atributos_prontos_para_o_catalogo(self) -> None:
        entities = extract_entities("quero a camiseta preta tamanho M")
        assert entities.attributes == {"cor": "preto", "tamanho": "M"}

    def test_extrai_valores_monetarios(self) -> None:
        entities = extract_entities("meu orçamento é até R$ 150,00")
        assert entities.money_values == [150.0]

    def test_mensagem_sem_entidades(self) -> None:
        assert extract_entities("oi").to_dict() == {}

    def test_extracao_combinada(self) -> None:
        entities = extract_entities(
            "quero 2 camisetas pretas tamanho M, cep 01310-100, email ana@example.com"
        )

        assert entities.quantity == 2
        assert entities.color == "preto"
        assert entities.size == "M"
        assert entities.cep == "01310100"
        assert entities.email == "ana@example.com"


class TestSentiment:
    """Análise de sentimento."""

    @pytest.mark.parametrize(
        "mensagem",
        ["adorei o produto!", "excelente atendimento", "perfeito, amei", "muito bom"],
    )
    def test_sentimento_positivo(self, mensagem: str) -> None:
        assert analyze_sentiment(mensagem) > 0.3

    @pytest.mark.parametrize(
        "mensagem",
        [
            "péssimo atendimento",
            "produto horrível, odiei",
            "isso é um absurdo",
            "veio com defeito, estou decepcionado",
        ],
    )
    def test_sentimento_negativo(self, mensagem: str) -> None:
        assert analyze_sentiment(mensagem) < -0.3

    @pytest.mark.parametrize("mensagem", ["qual o prazo de entrega", "tem em estoque"])
    def test_sentimento_neutro(self, mensagem: str) -> None:
        assert abs(analyze_sentiment(mensagem)) < 0.3

    def test_score_dentro_do_intervalo(self) -> None:
        for mensagem in ["MUITO PÉSSIMO HORRÍVEL ODIEI!!!", "perfeito maravilhoso amei!!!"]:
            score = analyze_sentiment(mensagem)
            assert -1.0 <= score <= 1.0

    def test_negacao_inverte_a_polaridade(self) -> None:
        assert analyze_sentiment("não gostei") < analyze_sentiment("gostei")

    def test_intensificador_amplifica(self) -> None:
        assert analyze_sentiment("muito ruim") < analyze_sentiment("ruim")

    def test_texto_vazio_e_neutro(self) -> None:
        assert analyze_sentiment("") == 0.0

    def test_helper_is_negative(self) -> None:
        assert is_negative("produto péssimo") is True
        assert is_negative("adorei tudo") is False


class TestLanguageDetection:
    """Detecção de idioma."""

    @pytest.mark.parametrize(
        ("mensagem", "esperado"),
        [
            ("quero comprar uma camiseta, obrigado", Language.PT),
            ("bom dia, você tem esse produto?", Language.PT),
            ("quiero comprar una camiseta, gracias", Language.ES),
            ("hola, cuánto cuesta el envío?", Language.ES),
            ("I want to buy this product, thanks", Language.EN),
            ("hello, how much is the shipping?", Language.EN),
        ],
    )
    def test_deteccao(self, mensagem: str, esperado: Language) -> None:
        assert detect_language(mensagem) is esperado

    def test_padrao_e_portugues(self) -> None:
        """Errar para PT custa menos do que responder no idioma errado."""
        assert detect_language("ok") is Language.PT
        assert detect_language("") is Language.PT
