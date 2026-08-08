# Architecture Decision Records

Registros das decisões estruturais do projeto — o que foi decidido, por quê, e o
que se abriu mão em troca.

Cada ADR é imutável depois de aceito. Mudança de rumo vira um ADR novo que
substitui o anterior (com `Status: substituído por ADR-NNN`).

| # | Decisão | Status |
| --- | --- | --- |
| [001](001-fsm-para-controle-da-conversa.md) | Máquina de estados explícita para controlar a conversa | aceito |
| [002](002-carrinho-em-jsonb.md) | Carrinho em JSONB no contexto da conversa | aceito |
| [003](003-resiliencia-do-llm.md) | Cinco camadas de resiliência para o LLM | aceito |
| [004](004-multi-tenant-por-store-id.md) | Multi-tenant por coluna `store_id` | aceito |
| [005](005-reserva-temporaria-de-estoque.md) | Reserva temporária de estoque com trava de linha | aceito |

## Formato

```markdown
# ADR NNN — Título no imperativo

- **Status**: proposto | aceito | substituído por ADR-NNN
- **Data**: AAAA-MM-DD

## Contexto
O problema e as forças em jogo.

## Decisão
O que foi decidido, em detalhe suficiente para alguém implementar.

## Consequências
### Positivas
### Negativas

## Alternativas consideradas
O que foi descartado e por quê — a parte mais útil para quem chega depois.
```
