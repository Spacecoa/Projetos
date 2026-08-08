"""Utilitários de NLP leve: intenção, entidades, sentimento e idioma.

A abordagem é baseada em léxicos e expressões regulares — determinística,
gratuita e com latência desprezível. Ela cobre a triagem que precisa acontecer
em *toda* mensagem (inclusive quando o LLM está fora do ar); a compreensão
profunda continua sendo responsabilidade do modelo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.utils.constants import ESCALATION_KEYWORDS, HUMAN_COMMAND, Intent, Language
from app.utils.helpers import clamp, normalize_text
from app.utils.validators import (
    normalize_cep,
    normalize_cpf,
    normalize_email,
    normalize_phone,
    only_digits,
)

# ---------------------------------------------------------------------------
# Classificação de intenção
# ---------------------------------------------------------------------------

#: Padrões por intenção. A ordem importa: intenções mais específicas primeiro.
_INTENT_PATTERNS: tuple[tuple[Intent, tuple[str, ...]], ...] = (
    (
        Intent.HUMANO,
        (
            r"/humano",
            r"falar com (?:um |uma |o |a )?(?:atendente|humano|pessoa|gente|vendedor)",
            r"quero (?:falar com|atendimento) (?:humano|pessoa|gente)",
            r"me (?:transfere|passa) para (?:um |uma )?(?:atendente|humano)",
            r"tem alguem ai",
            r"atendimento humano",
        ),
    ),
    (
        Intent.RECLAMACAO,
        (
            r"reclama(?:cao|r|ndo)",
            r"(?:esta|veio|chegou) (?:com )?defeito",
            r"produto (?:errado|quebrado|danificado|estragado)",
            r"nao funciona",
            r"pessimo",
            r"horrivel",
            r"absurdo",
            r"procon",
            r"golpe",
            r"fraude",
            r"me enrolando",
            r"insatisfeito",
            r"quero meu dinheiro de volta",
        ),
    ),
    (
        Intent.RASTREIO,
        (
            r"rastre(?:io|ar|amento)",
            r"onde (?:esta|ta) (?:o |meu )?(?:pedido|produto|encomenda|pacote)",
            r"codigo de rastreio",
            r"ja (?:foi )?envi(?:ou|ado)",
            r"quando (?:chega|entrega)",
            r"status do pedido",
            r"previsao de entrega",
        ),
    ),
    (
        Intent.TROCA,
        (
            r"troc(?:a|ar|o)",
            r"devolu(?:cao|ver)",
            r"devolver",
            r"garantia",
            r"nao serviu",
            r"tamanho errado",
            r"quero outro tamanho",
        ),
    ),
    (
        Intent.CANCELAR,
        (
            r"cancelar?(?: o)? pedido",
            r"quero cancelar",
            r"desisti(?:r)?(?: da compra)?",
            r"nao quero mais",
            r"anular (?:a )?compra",
        ),
    ),
    (
        Intent.COMPRAR,
        (
            r"quero (?:comprar|levar|um|uma|ver)",
            r"vou (?:levar|querer|ficar com)",
            r"me v[eê]",
            r"tem (?:disponivel|em estoque|no tamanho|na cor)",
            r"quanto (?:custa|e|sai|fica)",
            r"pre[cç]o",
            r"valor d[eoa]",
            r"fechar (?:o )?pedido",
            r"finalizar (?:a )?compra",
            r"adicionar ao carrinho",
            r"pode ser (?:esse|este|essa)",
            r"vou querer",
            r"procuro",
            r"estou procurando",
            r"voce(?:s)? (?:tem|vende)",
        ),
    ),
    (
        Intent.SAUDACAO,
        (
            r"^(?:oi+|ola+|opa|eae|e ai|salve|bom dia|boa tarde|boa noite|hey|hi|hello)\b",
            r"^tudo bem",
            r"^boa\b",
        ),
    ),
    (
        Intent.DESPEDIDA,
        (
            r"\b(?:tchau|ate mais|ate logo|falou|obrigad[oa](?: mesmo)?$|valeu|xau|adeus)\b",
            r"so isso mesmo",
            r"era so isso",
            r"^ok(?:ay)?[.! ]*$",
        ),
    ),
    (
        Intent.DUVIDA,
        (
            r"\?$",
            r"^(?:como|quando|onde|qual|quais|quanto|porque|por que|sera que)\b",
            r"\b(?:duvida|pergunta|informacao)\b",
            r"(?:aceita|parcela|frete|entrega|prazo|garantia|pagamento)",
            r"funciona como",
        ),
    ),
)

_COMPILED_INTENTS: tuple[tuple[Intent, tuple[re.Pattern[str], ...]], ...] = tuple(
    (intent, tuple(re.compile(pattern) for pattern in patterns))
    for intent, patterns in _INTENT_PATTERNS
)


def classify_intent(text: str) -> Intent:
    """Classifica a intenção principal de uma mensagem.

    Args:
        text: Texto da mensagem do cliente.

    Returns:
        A intenção de maior pontuação, ou :attr:`Intent.OUTRO` se nenhuma
        regra casar.

    >>> classify_intent("quero comprar um tênis")
    <Intent.COMPRAR: 'comprar'>
    """
    if not text or not text.strip():
        return Intent.OUTRO

    normalized = normalize_text(text)
    if HUMAN_COMMAND in text.lower():
        return Intent.HUMANO

    # A ordem de declaração é a prioridade: a primeira intenção que casa vence.
    # Contar ocorrências favoreceria DUVIDA, cujos padrões (interrogação, "quanto")
    # aparecem em quase toda pergunta de compra.
    for intent, patterns in _COMPILED_INTENTS:
        if any(pattern.search(normalized) for pattern in patterns):
            return intent
    return Intent.OUTRO


def needs_human_escalation(text: str) -> bool:
    """Indica se a mensagem contém gatilho explícito de escalonamento."""
    normalized = normalize_text(text)
    if HUMAN_COMMAND in (text or "").lower():
        return True
    return any(normalize_text(keyword) in normalized for keyword in ESCALATION_KEYWORDS)


# ---------------------------------------------------------------------------
# Extração de entidades
# ---------------------------------------------------------------------------

_CEP_RE = re.compile(r"\b(\d{5})[-.\s]?(\d{3})\b")
_CPF_RE = re.compile(r"\b(\d{3})[.\s]?(\d{3})[.\s]?(\d{3})[-.\s]?(\d{2})\b")
_EMAIL_RE = re.compile(r"\b[\w.%+\-]+@[\w.\-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+?55\s?)?\(?\d{2}\)?\s?9?\d{4}[-.\s]?\d{4}\b")
_QUANTITY_RE = re.compile(
    r"\b(\d{1,3})\s*(?:x|un|und|unid|unidades?|pe[çc]as?|itens?)\b|"
    r"\b(?:quero|leva[r]?|manda|coloca|adiciona)\s+(\d{1,3})\b"
)
_SIZE_RE = re.compile(
    r"\b(?:tamanho|tam\.?|numero|n[uú]mero)\s*[:\-]?\s*"
    r"(pp|p|m|g|gg|xg|xgg|\d{2}(?:[.,]5)?)\b|"
    r"\b(?:tam|tamanho)\s*(pp|p|m|g|gg|xg)\b"
)
_MONEY_RE = re.compile(r"(?:r\$\s*)?(\d{1,3}(?:\.\d{3})*(?:,\d{2})?|\d+(?:[.,]\d{1,2})?)")

#: Palavras numéricas por extenso frequentes em pedidos.
_WORD_NUMBERS: dict[str, int] = {
    "um": 1,
    "uma": 1,
    "dois": 2,
    "duas": 2,
    "tres": 3,
    "quatro": 4,
    "cinco": 5,
    "seis": 6,
    "sete": 7,
    "oito": 8,
    "nove": 9,
    "dez": 10,
    "onze": 11,
    "doze": 12,
    "uma duzia": 12,
    "duzia": 12,
}

#: Cores reconhecidas, mapeadas para a forma canônica usada no catálogo.
#: O padrão cobre gênero e plural ("preta", "pretas") para que a variação
#: escrita pelo cliente case com o atributo cadastrado.
_COLOR_PATTERNS: dict[str, str] = {
    "preto": r"pret[oa]s?",
    "branco": r"branc[oa]s?",
    "off white": r"off.?white",
    "azul": r"azul|azuis",
    "vermelho": r"vermelh[oa]s?",
    "verde": r"verdes?",
    "amarelo": r"amarel[oa]s?",
    "rosa": r"rosas?",
    "roxo": r"rox[oa]s?",
    "lilas": r"lilas",
    "cinza": r"cinzas?",
    "grafite": r"grafite",
    "bege": r"beges?",
    "nude": r"nude",
    "marrom": r"marrons?|marrom",
    "caramelo": r"caramelos?",
    "laranja": r"laranjas?",
    "dourado": r"dourad[oa]s?",
    "prata": r"prata|pratead[oa]s?",
    "vinho": r"vinho",
    "turquesa": r"turquesas?",
}

_COMPILED_COLORS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (canonical, re.compile(rf"\b(?:{pattern})\b")) for canonical, pattern in _COLOR_PATTERNS.items()
)

#: Normalização de tamanhos escritos por extenso.
_SIZE_ALIASES: dict[str, str] = {
    "pp": "PP",
    "p": "P",
    "m": "M",
    "g": "G",
    "gg": "GG",
    "xg": "XG",
    "xgg": "XGG",
}


@dataclass(slots=True)
class ExtractedEntities:
    """Entidades reconhecidas em uma mensagem."""

    cep: str | None = None
    cpf: str | None = None
    email: str | None = None
    phone: str | None = None
    quantity: int | None = None
    color: str | None = None
    size: str | None = None
    product_terms: list[str] = field(default_factory=list)
    money_values: list[float] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serializa apenas os campos preenchidos."""
        return {
            key: value
            for key, value in {
                "cep": self.cep,
                "cpf": self.cpf,
                "email": self.email,
                "phone": self.phone,
                "quantity": self.quantity,
                "color": self.color,
                "size": self.size,
                "product_terms": self.product_terms,
                "money_values": self.money_values,
            }.items()
            if value not in (None, [], "")
        }

    @property
    def attributes(self) -> dict[str, str]:
        """Cor/tamanho no formato usado pelo catálogo."""
        attributes: dict[str, str] = {}
        if self.color:
            attributes["cor"] = self.color
        if self.size:
            attributes["tamanho"] = self.size
        return attributes


#: Palavras ignoradas ao montar os termos de busca do produto.
_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "o",
        "as",
        "os",
        "de",
        "da",
        "do",
        "das",
        "dos",
        "e",
        "em",
        "um",
        "uma",
        "para",
        "por",
        "com",
        "sem",
        "que",
        "quero",
        "queria",
        "tem",
        "voce",
        "voces",
        "me",
        "meu",
        "minha",
        "ai",
        "la",
        "seu",
        "sua",
        "ver",
        "gostaria",
        "preciso",
        "procuro",
        "procurando",
        "estou",
        "ta",
        "esta",
        "qual",
        "quais",
        "quanto",
        "custa",
        "preco",
        "valor",
        "sobre",
        "esse",
        "essa",
        "este",
        "isso",
        "aquele",
        "bom",
        "boa",
        "dia",
        "tarde",
        "noite",
        "oi",
        "ola",
        "obrigado",
        "obrigada",
        "por favor",
        "favor",
        "pode",
        "poderia",
        "comprar",
        "levar",
        "mais",
        "menos",
        "muito",
        "bem",
        "sim",
        "nao",
        "ok",
        "blz",
        "beleza",
        "vcs",
        "vc",
    }
)


def extract_entities(text: str) -> ExtractedEntities:
    """Extrai entidades estruturadas de uma mensagem.

    Args:
        text: Texto original da mensagem (com acentos e pontuação).

    Returns:
        Instância de :class:`ExtractedEntities` com o que foi reconhecido.
    """
    entities = ExtractedEntities()
    if not text:
        return entities

    normalized = normalize_text(text)

    # E-mail antes do telefone: evita que o domínio numérico confunda o regex.
    email_match = _EMAIL_RE.search(text)
    if email_match:
        entities.email = normalize_email(email_match.group(0))

    cpf_match = _CPF_RE.search(text)
    if cpf_match:
        entities.cpf = normalize_cpf("".join(cpf_match.groups()))

    cep_match = _CEP_RE.search(text)
    if cep_match:
        candidate = normalize_cep(cep_match.group(1) + cep_match.group(2))
        # Um CPF contém sequências que casam com CEP; ignore se for parte dele.
        if candidate and (not entities.cpf or candidate not in entities.cpf):
            entities.cep = candidate

    for phone_match in _PHONE_RE.finditer(text):
        raw = phone_match.group(0)
        if entities.cpf and only_digits(raw) in entities.cpf:
            continue
        normalized_phone = normalize_phone(raw)
        if normalized_phone:
            entities.phone = normalized_phone
            break

    entities.quantity = _extract_quantity(normalized)
    entities.color = _extract_color(normalized)
    entities.size = _extract_size(normalized)
    entities.product_terms = _extract_product_terms(normalized)
    entities.money_values = _extract_money(text)

    return entities


def _extract_quantity(normalized: str) -> int | None:
    """Encontra a quantidade pedida (numeral ou por extenso)."""
    match = _QUANTITY_RE.search(normalized)
    if match:
        value = match.group(1) or match.group(2)
        if value and 0 < int(value) <= 999:
            return int(value)

    for word, number in _WORD_NUMBERS.items():
        if re.search(rf"\b(?:quero|leva[r]?|manda|coloca|adiciona)\s+{word}\b", normalized):
            return number
    return None


def _extract_color(normalized: str) -> str | None:
    """Encontra a cor mencionada e devolve sua forma canônica.

    Expressões explícitas ("cor azul") têm prioridade sobre menções soltas.
    """
    explicit = re.search(r"\bcor\s*[:\-]?\s*([a-z ]{3,20})", normalized)
    if explicit:
        candidate = explicit.group(1).strip()
        for canonical, pattern in _COMPILED_COLORS:
            if pattern.match(candidate) or pattern.search(candidate):
                return canonical

    for canonical, pattern in _COMPILED_COLORS:
        if pattern.search(normalized):
            return canonical
    return None


def _extract_size(normalized: str) -> str | None:
    """Encontra o tamanho/numeração mencionado."""
    match = _SIZE_RE.search(normalized)
    if not match:
        return None
    value = (match.group(1) or match.group(2) or "").strip()
    if not value:
        return None
    return _SIZE_ALIASES.get(value, value.upper())


def _extract_product_terms(normalized: str, *, limit: int = 6) -> list[str]:
    """Seleciona os termos relevantes para busca no catálogo."""
    words = re.findall(r"[a-z0-9]{3,}", normalized)
    terms: list[str] = []
    for word in words:
        if word in _STOPWORDS or word.isdigit():
            continue
        if word not in terms:
            terms.append(word)
        if len(terms) >= limit:
            break
    return terms


def _extract_money(text: str) -> list[float]:
    """Extrai valores monetários mencionados (apenas com R$ explícito)."""
    values: list[float] = []
    for match in re.finditer(r"r\$\s*([\d.,]+)", text, re.IGNORECASE):
        raw = match.group(1).replace(".", "").replace(",", ".")
        try:
            values.append(float(raw))
        except ValueError:
            continue
    return values


# ---------------------------------------------------------------------------
# Análise de sentimento
# ---------------------------------------------------------------------------

#: Léxico de polaridade (-1 a 1). Valores calibrados para conversa de varejo.
_SENTIMENT_LEXICON: dict[str, float] = {
    # positivo
    "otimo": 0.8,
    "otima": 0.8,
    "excelente": 0.9,
    "perfeito": 0.9,
    "perfeita": 0.9,
    "maravilhoso": 0.9,
    "maravilhosa": 0.9,
    "adorei": 0.9,
    "amei": 1.0,
    "amo": 0.8,
    "top": 0.7,
    "show": 0.7,
    "legal": 0.5,
    "bom": 0.5,
    "boa": 0.5,
    "bacana": 0.6,
    "gostei": 0.7,
    "obrigado": 0.4,
    "obrigada": 0.4,
    "valeu": 0.4,
    "massa": 0.6,
    "lindo": 0.7,
    "linda": 0.7,
    "rapido": 0.5,
    "sensacional": 0.9,
    "incrivel": 0.85,
    "satisfeito": 0.7,
    "satisfeita": 0.7,
    "recomendo": 0.8,
    "parabens": 0.7,
    "sim": 0.2,
    "quero": 0.3,
    "fechado": 0.5,
    "combinado": 0.4,
    "certo": 0.2,
    # negativo
    "ruim": -0.7,
    "pessimo": -0.95,
    "pessima": -0.95,
    "horrivel": -0.95,
    "terrivel": -0.9,
    "odiei": -0.95,
    "odio": -0.9,
    "detestei": -0.9,
    "insatisfeito": -0.8,
    "insatisfeita": -0.8,
    "decepcionado": -0.85,
    "decepcionada": -0.85,
    "decepcao": -0.85,
    "absurdo": -0.85,
    "absurda": -0.85,
    "inaceitavel": -0.9,
    "vergonha": -0.85,
    "palhacada": -0.9,
    "roubo": -0.95,
    "golpe": -1.0,
    "fraude": -1.0,
    "enganado": -0.9,
    "enganada": -0.9,
    "defeito": -0.75,
    "quebrado": -0.75,
    "quebrada": -0.75,
    "estragado": -0.8,
    "errado": -0.6,
    "errada": -0.6,
    "atrasado": -0.7,
    "atraso": -0.7,
    "demorado": -0.6,
    "demora": -0.6,
    "caro": -0.4,
    "caro demais": -0.6,
    "nunca": -0.4,
    "cansei": -0.7,
    "procon": -0.9,
    "advogado": -0.8,
    "reclamacao": -0.7,
    "reclamar": -0.7,
    "problema": -0.5,
    "problemas": -0.6,
    "nao funciona": -0.8,
    "furada": -0.8,
    "lixo": -0.95,
    "pare": -0.5,
}

#: Intensificadores e atenuadores aplicados ao termo seguinte.
_INTENSIFIERS: dict[str, float] = {
    "muito": 1.5,
    "super": 1.5,
    "extremamente": 1.8,
    "bem": 1.2,
    "demais": 1.5,
    "totalmente": 1.6,
    "completamente": 1.6,
    "bastante": 1.3,
    "pouco": 0.5,
    "meio": 0.6,
    "levemente": 0.5,
}

#: Negadores que invertem a polaridade do termo seguinte.
_NEGATORS: frozenset[str] = frozenset({"nao", "nunca", "jamais", "nem", "sem"})


def analyze_sentiment(text: str) -> float:
    """Calcula a polaridade de uma mensagem.

    Considera intensificadores, negação e sinais gráficos (caixa alta,
    exclamações repetidas), que em conversa de varejo carregam bastante
    informação emocional.

    Args:
        text: Texto da mensagem.

    Returns:
        Score entre -1.0 (muito negativo) e 1.0 (muito positivo); 0.0 neutro.

    >>> analyze_sentiment("produto excelente, amei!") > 0.5
    True
    """
    if not text or not text.strip():
        return 0.0

    normalized = normalize_text(text)

    # Expressões compostas primeiro (ex.: "nao funciona").
    score = 0.0
    matches = 0
    for phrase, weight in _SENTIMENT_LEXICON.items():
        if " " in phrase and phrase in normalized:
            score += weight
            matches += 1
            normalized = normalized.replace(phrase, " ")

    # Tokeniza ignorando pontuação: "péssimo!" precisa casar com "pessimo".
    words = re.findall(r"[a-z0-9]+", normalized)
    for index, word in enumerate(words):
        weight = _SENTIMENT_LEXICON.get(word)
        if weight is None:
            continue

        modifier = 1.0
        for offset in (1, 2):
            if index - offset < 0:
                break
            previous = words[index - offset]
            if previous in _NEGATORS:
                modifier *= -1.0
                break
            if previous in _INTENSIFIERS:
                modifier *= _INTENSIFIERS[previous]

        score += weight * modifier
        matches += 1

    if matches == 0:
        return 0.0

    score /= matches

    # Sinais gráficos amplificam a emoção já detectada.
    letters = [char for char in text if char.isalpha()]
    if len(letters) > 6:
        uppercase_ratio = sum(1 for char in letters if char.isupper()) / len(letters)
        if uppercase_ratio > 0.7:
            score *= 1.3
    if "!!" in text or "??" in text:
        score *= 1.15

    return round(clamp(score, -1.0, 1.0), 3)


def is_negative(text: str, *, threshold: float = -0.3) -> bool:
    """Indica se a mensagem tem sentimento negativo relevante."""
    return analyze_sentiment(text) <= threshold


# ---------------------------------------------------------------------------
# Detecção de idioma
# ---------------------------------------------------------------------------

_LANGUAGE_MARKERS: dict[Language, tuple[str, ...]] = {
    Language.PT: (
        "voce",
        "vc",
        "obrigado",
        "obrigada",
        "quero",
        "preciso",
        "muito",
        "produto",
        "compra",
        "entrega",
        "quanto",
        "tamanho",
        "nao",
        "sim",
        "por favor",
        "bom dia",
        "boa tarde",
        "boa noite",
        "tudo bem",
    ),
    Language.ES: (
        "quiero",
        "gracias",
        "por favor",
        "cuanto",
        "cuánto",
        "necesito",
        "compra",
        "envio",
        "envío",
        "tamaño",
        "cómo",
        "usted",
        "buenos dias",
        "buenas tardes",
        "hola",
        "producto",
        "está",
        "también",
    ),
    Language.EN: (
        "want",
        "thanks",
        "thank you",
        "please",
        "how much",
        "need",
        "shipping",
        "size",
        "hello",
        "good morning",
        "product",
        "order",
        "delivery",
        "the",
        "you",
    ),
}


def detect_language(text: str) -> Language:
    """Detecta o idioma da mensagem entre português, espanhol e inglês.

    Português é o padrão: é a língua da maioria absoluta das lojas atendidas,
    e errar para PT é menos custoso do que responder em outro idioma.
    """
    if not text or len(text.strip()) < 3:
        return Language.PT

    normalized = normalize_text(text)
    words = set(normalized.split())

    scores: dict[Language, int] = {}
    for language, markers in _LANGUAGE_MARKERS.items():
        score = 0
        for marker in markers:
            if " " in marker:
                score += 2 if marker in normalized else 0
            elif marker in words:
                score += 1
        scores[language] = score

    # Marcadores ortográficos exclusivos desempatam com força.
    raw = text.lower()
    if any(char in raw for char in "ãõçâê") or " ç" in raw:
        scores[Language.PT] = scores.get(Language.PT, 0) + 3
    if "ñ" in raw or "¿" in raw or "¡" in raw:
        scores[Language.ES] = scores.get(Language.ES, 0) + 3

    best = max(scores.items(), key=lambda item: item[1])
    return best[0] if best[1] > 0 else Language.PT
