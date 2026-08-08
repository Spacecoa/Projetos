# ADR 003 — Cinco camadas de resiliência para o LLM

- **Status**: aceito
- **Data**: 2026-01-16

## Contexto

O agente depende de um provedor externo de LLM para praticamente toda resposta.
Esse provedor tem rate limits, picos de latência e indisponibilidades — e, do
outro lado, há um cliente esperando no WhatsApp.

O custo de uma falha aqui não é um HTTP 500 numa tela: é uma pessoa sem resposta
durante uma tentativa de compra. E como o WhatsApp não tem "recarregar a
página", o silêncio costuma encerrar a conversa.

## Decisão

Empilhamos cinco camadas, aplicadas nesta ordem
(`app/services/llm_service.py`):

1. **Cache Redis** (TTL 5 min). A chave combina loja, estado, hash da mensagem e
   assinatura do catálogo (IDs + preço + status de estoque). Respostas com ação
   colateral ou com pedido de handoff **nunca** são cacheadas — reaproveitá-las
   duplicaria carrinho ou ticket.
2. **Retry com backoff exponencial** (1 s, 2 s, 4 s, teto 8 s) apenas para erros
   classificados como transitórios: rate limit, timeout, conexão, 5xx.
3. **Fallback de modelo**: falhando o primário (`gpt-4o-mini`), tenta o
   secundário (`gpt-3.5-turbo`). Erros permanentes (modelo inexistente,
   autenticação) pulam direto para o próximo modelo, sem gastar tentativas.
4. **Circuit breaker** (5 falhas → abre por 60 s → half-open). Enquanto aberto,
   as chamadas são recusadas na hora: esperar um timeout de 30 s por resposta de
   um serviço sabidamente fora do ar só piora a experiência.
5. **Resposta pré-programada por estado** (`FALLBACK_RESPONSES`) com
   escalonamento automático para humano.

O parser (`app/prompts/response_parser.py`) é a sexta rede: aceita JSON em
markdown, com texto ao redor, com campos em português, e — se nada disso
funcionar — usa o texto puro do modelo como mensagem. Ficar mudo nunca é opção.

## Consequências

### Positivas

- O cliente sempre recebe uma resposta coerente, mesmo com o provedor fora.
- O cache corta custo e latência em conversas repetitivas ("qual o frete?",
  "tem em estoque?"), que são a maioria.
- O circuit breaker evita o efeito cascata: sem ele, cada mensagem ficaria 30 s
  presa esperando timeout, esgotando o pool de conexões.
- O estado do circuito é exposto em `/health/circuits`, o que torna o problema
  visível antes de o cliente reclamar.

### Negativas

- Complexidade real: cinco camadas são cinco lugares onde pode haver bug. Elas
  são cobertas por 24 testes em `tests/unit/test_llm_service.py`.
- O circuit breaker é **por processo**, não distribuído. Com 10 réplicas, cada
  uma descobre a falha por conta própria. Aceitamos: o objetivo é proteger o
  processo local, não manter consenso global — e um breaker distribuído
  adicionaria uma dependência no caminho crítico de toda mensagem.
- O cache pode servir uma resposta levemente desatualizada por até 5 minutos.
  Como a chave inclui preço e status de estoque, mudanças nesses campos
  invalidam a entrada naturalmente.

## Alternativas consideradas

**Apenas retry.** Simples, mas transforma indisponibilidade em latência: com o
provedor fora, cada mensagem gastaria 3 tentativas × 30 s antes de falhar.

**Fila com processamento assíncrono e resposta posterior.** Resolveria a
disponibilidade, mas o cliente ficaria sem retorno por minutos. Em venda por
WhatsApp, demora é abandono.

**Modelo local como fallback.** Elimina a dependência externa, mas exige GPU no
cluster e um segundo prompt calibrado. Desproporcional para o ganho — as
respostas pré-programadas já cobrem o caso degradado, e o handoff humano cobre o
resto.
