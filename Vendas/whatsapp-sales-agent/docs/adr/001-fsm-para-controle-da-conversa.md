# ADR 001 — Máquina de estados explícita para controlar a conversa

- **Status**: aceito
- **Data**: 2026-01-15

## Contexto

O agente precisa conduzir o cliente por um funil de vendas com etapas bem
definidas: entender a necessidade, apresentar opções, esclarecer dúvidas,
fechar, cobrar e acompanhar a entrega.

A alternativa óbvia — e mais barata de escrever — seria dar ao LLM todo o
histórico e deixá-lo decidir sozinho o que fazer a cada mensagem, no estilo
"agente autônomo com ferramentas".

## Decisão

Implementamos uma **máquina de estados finita explícita**
(`app/services/conversation_service.py` + `ALLOWED_TRANSITIONS` em
`app/utils/constants.py`). O LLM *sugere* a próxima etapa; a FSM valida e
decide. Transições inválidas são descartadas com log, não aplicadas.

O estado corrente também determina, antes de qualquer chamada ao modelo, quais
dados entram no contexto: em `presenting_options` buscamos o catálogo, em
`checkout` cotamos o frete, em `payment_pending` consultamos o pedido.

## Consequências

### Positivas

- **Comportamento previsível.** O modelo não pula do "oi" direto para a
  cobrança porque interpretou mal uma frase. Isso é testável: 21 transições
  válidas e inválidas são verificadas em `tests/unit/test_fsm.py`.
- **Contexto enxuto.** Só o que a etapa exige é enviado ao modelo, o que reduz
  custo por mensagem e diminui a chance de alucinação sobre dados irrelevantes.
- **Ações automáticas confiáveis.** Reservar estoque, cotar frete e gerar
  cobrança acontecem por código, disparados pela etapa — não pela boa vontade do
  modelo em chamar a ferramenta certa.
- **Degradação graciosa.** Com o LLM fora do ar, cada estado tem uma resposta
  pré-programada coerente (`FALLBACK_RESPONSES`). O atendimento continua, ainda
  que mais pobre.
- **Observabilidade.** O funil de conversão sai naturalmente dos estados
  percorridos.

### Negativas

- Mais código para manter do que um laço de agente autônomo.
- Conversas que não seguem o funil (cliente que muda de assunto o tempo todo)
  precisam de transições de escape — resolvemos permitindo que vários estados
  voltem para `presenting_options` e que **qualquer** estado vá para
  `human_handoff`.
- Adicionar uma etapa nova exige mexer no mapa de transições.

## Alternativas consideradas

**Agente autônomo com tool calling.** Mais flexível e menos código, mas o
comportamento passa a depender inteiramente do modelo. Em vendas isso custa
dinheiro real: um modelo que decide sozinho aplicar desconto, prometer prazo ou
confirmar um pedido sem estoque gera prejuízo direto e problema jurídico. A
flexibilidade não compensa.

**Fluxo hard-coded sem LLM (árvore de decisão).** Totalmente previsível, mas
incapaz de lidar com a variedade de como as pessoas escrevem no WhatsApp. Foi
justamente o limite desse modelo que motivou o uso de LLM.
