"""Prompt de classificação de intenção via LLM.

Usado apenas quando o classificador determinístico de
:mod:`app.services.nlp_utils` devolve :attr:`Intent.OUTRO` — a maioria das
mensagens é resolvida sem gastar token.
"""

from __future__ import annotations

from app.utils.constants import Intent

#: Descrição de cada categoria, usada no prompt.
INTENT_DESCRIPTIONS: dict[Intent, str] = {
    Intent.COMPRAR: "quer comprar, ver preço, disponibilidade ou fechar pedido",
    Intent.DUVIDA: "tem uma dúvida sobre produto, frete, pagamento ou política",
    Intent.RECLAMACAO: "está reclamando, insatisfeito ou relatando um problema",
    Intent.RASTREIO: "quer saber onde está o pedido ou o código de rastreio",
    Intent.TROCA: "quer trocar, devolver ou acionar a garantia",
    Intent.CANCELAR: "quer cancelar um pedido ou desistir da compra",
    Intent.SAUDACAO: "está apenas cumprimentando, sem pedido concreto ainda",
    Intent.DESPEDIDA: "está encerrando a conversa ou agradecendo",
    Intent.HUMANO: "pede explicitamente para falar com um atendente humano",
    Intent.OUTRO: "não se encaixa em nenhuma das categorias acima",
}

CLASSIFIER_SYSTEM_PROMPT = (
    """Você é um classificador de intenções de mensagens de \
clientes de e-commerce no WhatsApp.

Categorias possíveis:
"""
    + "\n".join(
        f"- {intent.value}: {description}" for intent, description in INTENT_DESCRIPTIONS.items()
    )
    + """

Responda APENAS com o nome da categoria, em minúsculas, sem pontuação, sem \
explicação e sem nenhuma outra palavra."""
)


def build_intent_prompt(message: str, *, history: list[str] | None = None) -> list[dict[str, str]]:
    """Monta as mensagens de chat para a classificação de intenção.

    Args:
        message: Mensagem a classificar.
        history: Últimas mensagens do cliente, para desambiguar respostas curtas
            como "sim" ou "esse mesmo".

    Returns:
        Lista de mensagens no formato da API de chat.
    """
    context = ""
    if history:
        recent = "\n".join(f"- {item}" for item in history[-3:])
        context = f"Mensagens anteriores do cliente:\n{recent}\n\n"

    return [
        {"role": "system", "content": CLASSIFIER_SYSTEM_PROMPT},
        {"role": "user", "content": f"{context}Mensagem a classificar:\n{message}"},
    ]


def parse_intent_response(raw: str | None) -> Intent:
    """Converte a resposta do classificador em :class:`Intent`.

    Tolera respostas com pontuação, aspas ou uma frase envolvendo a categoria.

    Args:
        raw: Texto devolvido pelo modelo.

    Returns:
        A intenção reconhecida, ou :attr:`Intent.OUTRO`.
    """
    if not raw:
        return Intent.OUTRO

    cleaned = raw.strip().lower().strip("\"'.` \n")
    try:
        return Intent(cleaned)
    except ValueError:
        pass

    for intent in Intent:
        if intent.value in cleaned:
            return intent
    return Intent.OUTRO
