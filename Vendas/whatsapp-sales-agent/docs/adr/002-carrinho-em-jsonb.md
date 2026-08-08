# ADR 002 — Carrinho em JSONB no contexto da conversa

- **Status**: aceito
- **Data**: 2026-01-15

## Contexto

Durante o atendimento o cliente monta um carrinho: adiciona itens, muda a
quantidade, troca a cor, remove tudo e recomeça. Só quando ele decide fechar é
que existe um pedido de verdade.

Precisávamos decidir onde esse carrinho intermediário mora.

## Decisão

O carrinho vive em `conversations.context['cart']`, uma coluna **JSONB**, com a
estrutura `{"items": [...], "subtotal": 0.0}`. Cada item carrega
`product_id`, `name`, `sku`, `quantity`, `unit_price`, `attributes`,
`weight_grams` e `dimensions`.

Quando o cliente confirma, o carrinho é materializado em um `Order` — aí sim
uma entidade de primeira classe, com número sequencial, status e itens
congelados no preço praticado.

O acesso é encapsulado nas propriedades `cart`, `cart_items`, `cart_total` e
nos métodos `set_cart` / `clear_cart` do modelo `Conversation`.

## Consequências

### Positivas

- **Stateless de verdade.** O carrinho está no banco compartilhado, não na
  memória do processo nem em sessão. Qualquer réplica continua o atendimento —
  requisito para o autoscaling horizontal.
- **Sem lixo no schema.** A maioria dos carrinhos nunca vira pedido. Uma tabela
  `cart_items` normalizada acumularia milhões de linhas órfãs que ninguém
  consulta.
- **Escrita barata.** Trocar a cor de um item é um `UPDATE` de uma linha, não um
  `DELETE` + `INSERT` em outra tabela.
- **Estrutura flexível.** Atributos variam por segmento (cor/tamanho em moda,
  voltagem em eletrônicos, sabor em pet). JSONB acomoda isso sem migração.

### Negativas

- **Não dá para consultar analiticamente com SQL puro.** "Quais produtos mais
  aparecem em carrinhos abandonados?" exige percorrer JSONB. Mitigamos gravando
  eventos `ADDED_TO_CART` em `analytics_events`, que é a tabela usada nos
  relatórios.
- **Sem integridade referencial.** Um `product_id` no carrinho pode apontar para
  um produto removido. Por isso todo item é revalidado contra o catálogo antes
  de virar pedido (`OrderService.confirm_order`).
- **Cuidado com mutação.** SQLAlchemy só marca o JSONB como sujo quando o
  atributo é reatribuído. Mutar o dicionário no lugar não gera `UPDATE` — daí a
  existência de `update_context()` e `set_cart()`, que sempre reatribuem. Este é
  o erro mais fácil de cometer neste código.

## Alternativas consideradas

**Tabela `cart_items` normalizada.** Integridade referencial e consulta fácil,
ao custo de lixo em volume e de mais uma junção em cada turno da conversa. O
carrinho é efêmero por natureza; tratá-lo como entidade permanente é modelar
errado.

**Carrinho no Redis.** Escrita ainda mais barata, mas o carrinho passaria a ser
volátil: um `FLUSHDB` ou um despejo por `allkeys-lru` apagaria carrinhos de
clientes reais. Usamos o Redis para cache e rate limit — coisas que podem sumir
sem prejuízo.
