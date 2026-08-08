# ADR 005 — Reserva temporária de estoque com trava de linha

- **Status**: aceito
- **Data**: 2026-01-17

## Contexto

Entre "quero esse" e "paguei" passam minutos: o cliente confirma a cor, pergunta
o frete, decide a forma de pagamento, copia o Pix e vai até o app do banco.

Nesse intervalo, duas coisas ruins podem acontecer:

1. **Overselling** — outra conversa vende a mesma última unidade, e a loja
   precisa cancelar um pedido já pago.
2. **Estoque travado** — o carrinho abandonado bloqueia unidades para sempre,
   e o produto some da vitrine sem ter sido vendido.

## Decisão

Separamos o estoque em duas quantidades no modelo `Product`:

- `stock_quantity` — o que existe fisicamente.
- `reserved_quantity` — o que está comprometido em carrinhos abertos.
- `available_quantity` (derivado) — o que pode ser oferecido = físico − reservado.

Toda busca de catálogo filtra por `stock_quantity > reserved_quantity`.

**Reserva** (`CatalogService.reserve_stock`): cria uma linha em
`stock_reservations` com `expires_at = agora + 30 min` e incrementa
`reserved_quantity`. A leitura do produto usa `SELECT … FOR UPDATE`, o que
serializa duas conversas disputando a mesma unidade — a segunda espera a
primeira e vê o estoque já decrementado.

**Expiração**: a task `release_expired_reservations_task` roda a cada 5 minutos
e devolve o estoque de reservas vencidas.

**Efetivação** (`commit_stock`): na confirmação do pagamento, baixa o físico e a
reserva ao mesmo tempo, e incrementa `sales_count`.

**Cancelamento**: pedido não pago libera a reserva; pedido pago devolve ao
estoque físico.

## Consequências

### Positivas

- Sem overselling em condição de corrida — garantido pelo banco, não por
  otimismo. Coberto por `test_reserva_diminui_disponibilidade` e
  `test_reserva_acima_do_estoque_falha`.
- Sem estoque travado: toda reserva tem prazo, e o prazo é varrido
  automaticamente.
- Escassez honesta. "Restam 2 unidades" no prompt reflete o disponível real, não
  o físico — o agente nunca promete o que já está comprometido.
- A reserva do pedido dura o prazo do Pix + 10 min de folga, alinhando o tempo de
  reserva ao tempo real de decisão.

### Negativas

- `SELECT … FOR UPDATE` serializa o acesso ao produto. Num pico sobre um único
  item campeão de vendas isso vira gargalo. Aceitável: o lock é curto (uma
  leitura e um incremento) e a alternativa — vender o que não existe — é pior.
- No SQLite (usado nos testes unitários) não há `FOR UPDATE`; o código detecta o
  dialeto e o omite. A garantia real só existe em PostgreSQL, o que reforça
  rodar a suíte contra PostgreSQL antes de um release.
- Uma tabela a mais para manter e varrer.
- Produtos em pré-venda (`PRE_ORDER`) ignoram a reserva por definição — é uma
  decisão comercial deliberada, não uma brecha.

## Alternativas consideradas

**Sem reserva, checagem só no fechamento.** Simples, mas garante overselling em
qualquer promoção: várias conversas passam pela checagem antes de qualquer uma
concluir.

**Reserva no Redis com TTL nativo.** O TTL resolveria a expiração de graça, mas
o estoque passaria a viver fora do banco: um despejo por memória ou um restart
sem persistência corromperia a contagem. Estoque é dado transacional.

**Bloqueio otimista com número de versão.** Evita o lock, mas transfere o
problema para o cliente da API, que precisa tratar retry — e, na prática, o
retry aconteceria no meio de uma conversa de WhatsApp.
