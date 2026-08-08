# ADR 004 — Multi-tenant por coluna `store_id`

- **Status**: aceito
- **Data**: 2026-01-16

## Contexto

O sistema atende várias lojas na mesma instalação. Cada loja tem catálogo,
clientes, conversas, pedidos, usuários e configuração de agente próprios, e o
vazamento de dados entre lojas seria um incidente grave.

As três abordagens clássicas: banco por tenant, schema por tenant, ou coluna
discriminadora.

## Decisão

**Coluna `store_id` em todas as tabelas de domínio**, com o isolamento aplicado
na camada de serviço.

Regras que sustentam a decisão:

- Todo método de serviço que consulta dados recebe `store_id` como primeiro
  parâmetro obrigatório — não como filtro opcional.
- Recurso de outra loja é tratado como **inexistente** (404), nunca como
  proibido (403): responder 403 confirmaria a existência do recurso.
- O `store_id` vem do token JWT no painel e do header `X-Store-Slug` nos
  webhooks; nunca de um parâmetro que o cliente possa escolher.
- Índices compostos começam por `store_id`
  (`ix_products_store_category`, `ix_orders_store_status`, …), o que mantém as
  consultas por loja eficientes mesmo com a base crescendo.
- Unicidade é sempre por loja: `uq_customers_store_phone`,
  `uq_products_store_sku`, `uq_orders_store_number`. O mesmo telefone pode ser
  cliente de duas lojas sem conflito.

## Consequências

### Positivas

- **Migrações triviais.** Um `alembic upgrade head` cobre todos os tenants.
  Com schema por tenant, uma migração em 500 lojas é uma operação de risco.
- **Operação simples.** Um pool de conexões, um backup, um conjunto de métricas.
- **Onboarding barato.** Criar uma loja é um `INSERT`, não provisionar um banco.
- **Consultas cross-tenant possíveis** para operação (fila de handoff agregada,
  faturamento da plataforma).

### Negativas

- **O isolamento depende de disciplina de código.** Esquecer um `WHERE store_id`
  vaza dados. Mitigações: `store_id` obrigatório na assinatura dos métodos, um
  `_base_query()` por serviço que já aplica o filtro, e testes explícitos de
  isolamento (`test_isolamento_multi_tenant` em catálogo, pedidos e handoff).
- **Sem isolamento físico.** Uma loja com volume atípico compete por recursos com
  as demais. Aceitável no porte alvo; se necessário, um tenant grande pode ser
  movido para uma instalação dedicada sem mudança de código.
- **Compliance.** Clientes que exigem separação física de dados não são
  atendidos por este modelo.

## Alternativas consideradas

**Schema por tenant.** Isolamento melhor e ainda em um só banco, mas migrar N
schemas é operacionalmente pesado e o PostgreSQL degrada com milhares de
schemas. O ganho de segurança não compensa o custo de operação.

**Banco por tenant.** Isolamento máximo — e custo máximo. Inviável para lojas
pequenas, que são o público alvo.

**Row-Level Security do PostgreSQL.** Tecnicamente a melhor defesa: o banco
recusaria o vazamento mesmo com bug na aplicação. Ficou de fora nesta versão
porque exige `SET app.current_store` em cada conexão do pool, o que complica o
uso com asyncpg e Celery. É a evolução natural deste ADR se o número de tenants
crescer.
