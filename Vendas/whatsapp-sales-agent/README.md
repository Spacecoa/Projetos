# WhatsApp Sales Agent

Agente de vendas inteligente para WhatsApp, **multi-tenant**, voltado a lojas de
varejo. O agente conduz o cliente do "oi" até o pedido pago: entende a
necessidade, busca no catálogo real, monta o carrinho, calcula o frete, gera a
cobrança e acompanha a entrega — escalando para um atendente humano sempre que
a conversa sai do que ele consegue resolver com segurança.

[![Python](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688.svg)](https://fastapi.tiangolo.com/)
[![Coverage](https://img.shields.io/badge/coverage-82%25-brightgreen.svg)](#testes)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](#licença)

---

## Índice

- [O que o sistema faz](#o-que-o-sistema-faz)
- [Arquitetura](#arquitetura)
- [Começando](#começando)
- [Configuração da loja](#configuração-da-loja)
- [Endpoints](#endpoints)
- [Testes](#testes)
- [Deploy](#deploy)
- [Segurança e LGPD](#segurança-e-lgpd)
- [Observabilidade](#observabilidade)
- [Decisões de arquitetura](#decisões-de-arquitetura)
- [Estrutura do projeto](#estrutura-do-projeto)

---

## O que o sistema faz

### Atendimento

O coração do sistema é uma **máquina de estados finita** que governa a conversa.
Cada mensagem recebida passa por um pipeline determinístico antes de chegar ao
LLM — o que mantém o comportamento previsível mesmo quando o modelo erra:

```
mensagem → sanitização → intenção/entidades/sentimento → checagem de escalonamento
        → ações de entrada do estado (busca catálogo, cota frete…)
        → LLM (com catálogo, histórico e carrinho no contexto)
        → execução das ações pedidas → transição validada → resposta
```

Estados: `greeting → need_identification → presenting_options →
answering_questions → cart_review → checkout → payment_pending →
order_confirmed → post_sale`. De **qualquer** estado a conversa pode ir para
`human_handoff`; só o painel a devolve ao bot.

### Escalonamento para humano

Dispara automaticamente quando:

| Gatilho | Prioridade |
| --- | --- |
| Reclamação ("defeito", "procon", sentimento muito negativo) | 🚨 urgente |
| Comando `/humano` ou pedido explícito por atendente | ⚠️ alta |
| Sentimento negativo em 2 mensagens seguidas | ⚠️ alta |
| 3 mensagens sem o agente entender | 🔔 normal |
| Mais de 15 min parado no mesmo estado | 🔔 normal |
| Limite de mensagens do bot (configurável por loja) | 🔔 normal |

### Vendas

- Busca full-text no catálogo (PostgreSQL `tsvector` com pesos por campo).
- Cross-sell e up-sell — curadoria manual do produto, com inferência por
  categoria/faixa de preço como fallback.
- Reserva temporária de estoque (30 min) com `SELECT … FOR UPDATE`, para que
  duas conversas não vendam a mesma última unidade.
- Cupons, frete (Melhor Envio/Correios) e pagamento (Pix, cartão, boleto).
- Follow-up de carrinho abandonado, lembrete de pagamento, aviso de envio e
  pedido de avaliação — tudo agendado no Celery.

### Resiliência

Nenhuma falha de terceiro deixa o cliente sem resposta:

1. **Cache Redis** de respostas idênticas no mesmo estado (TTL 5 min).
2. **Retry com backoff exponencial** para erros transitórios.
3. **Modelo de fallback** (`gpt-4o-mini` → `gpt-3.5-turbo`).
4. **Circuit breaker** por serviço externo (LLM, WhatsApp, pagamento, frete).
5. **Respostas pré-programadas** por estado, quando tudo o mais falha.

O mesmo vale para o frete: se a transportadora não responde, o sistema devolve
uma estimativa local conservadora em vez de perder a venda.

---

## Arquitetura

```
                    ┌──────────────┐
   WhatsApp ───────▶│ evolution-api│
                    └──────┬───────┘
                           │ webhook
                    ┌──────▼───────────────────────────────┐
                    │  FastAPI (3+ réplicas, stateless)    │
                    │  ┌────────────────────────────────┐  │
                    │  │ ConversationService (FSM)      │  │
                    │  ├────────────────────────────────┤  │
                    │  │ LLM · Catálogo · Pedido ·      │  │
                    │  │ Pagamento · Frete · Handoff    │  │
                    │  └────────────────────────────────┘  │
                    └───┬───────────────┬──────────────┬───┘
                        │               │              │
                ┌───────▼──────┐ ┌──────▼─────┐ ┌──────▼──────┐
                │ PostgreSQL 15│ │  Redis 7   │ │ OpenAI/MP/  │
                │ (estado)     │ │ (cache,    │ │ Melhor Envio│
                │              │ │  fila, RL) │ │             │
                └──────────────┘ └──────┬─────┘ └─────────────┘
                                        │ broker
                                 ┌──────▼──────────────┐
                                 │ Celery worker + beat│
                                 └─────────────────────┘
```

**Stateless por construção**: o estado da conversa (inclusive o carrinho) vive
no PostgreSQL, e o cache/rate limit no Redis. Qualquer réplica atende qualquer
mensagem — o autoscaling horizontal não exige sessão pegajosa.

**Multi-tenant por construção**: toda tabela tem `store_id` e toda consulta de
serviço filtra por ele. Os webhooks identificam a loja pelo header
`X-Store-Slug`; o painel, pelo `store_id` do token JWT.

### Stack

| Camada | Tecnologia |
| --- | --- |
| API | FastAPI + Uvicorn, Pydantic v2 |
| Banco | PostgreSQL 15 (asyncpg, SQLAlchemy 2.0 async) |
| Cache/fila | Redis 7 |
| Tarefas | Celery (worker + beat) |
| LLM | OpenAI `gpt-4o-mini`, fallback `gpt-3.5-turbo` |
| WhatsApp | evolution-api (ou Twilio) |
| Pagamento | MercadoPago (Pix, cartão, boleto) |
| Frete | Melhor Envio ou Correios |
| Logs | loguru, JSON estruturado |
| Métricas | prometheus-client |

---

## Começando

### Pré-requisitos

- Docker e Docker Compose, **ou** Python 3.11+ com PostgreSQL 15 e Redis 7.
- Uma chave da OpenAI.
- Uma instância da evolution-api (o Compose já sobe uma).

### Subindo com Docker Compose

```bash
cd Vendas/whatsapp-sales-agent

cp .env.example .env
# Gere os segredos obrigatórios:
python -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(48))" >> .env
python -c "import secrets; print('JWT_SECRET=' + secrets.token_urlsafe(48))"  >> .env
python -c "import base64,os; print('ENCRYPTION_KEY=' + base64.b64encode(os.urandom(32)).decode())" >> .env
# Edite o .env e preencha OPENAI_API_KEY, EVOLUTION_API_KEY e MERCADOPAGO_ACCESS_TOKEN.

docker compose up -d
docker compose logs -f app
```

A API sobe em <http://localhost:8000> — documentação interativa em
<http://localhost:8000/docs>.

Para conectar o WhatsApp, leia o QR Code da instância:

```bash
curl -H "apikey: $EVOLUTION_API_KEY" \
  -X POST http://localhost:8080/instance/create \
  -H 'Content-Type: application/json' \
  -d '{"instanceName":"sales-agent","qrcode":true,"integration":"WHATSAPP-BAILEYS"}'
```

Suba também o Prometheus e o Grafana, se quiser:

```bash
docker compose --profile observability up -d
```

### Rodando localmente sem Docker

```bash
poetry install
cp .env.example .env   # preencha os segredos como acima

# Suba apenas as dependências:
docker compose up -d postgres redis

poetry run alembic upgrade head
poetry run uvicorn app.main:app --reload

# Em outro terminal:
poetry run celery -A app.tasks.celery_app:celery_app worker --loglevel=info
poetry run celery -A app.tasks.celery_app:celery_app beat  --loglevel=info
```

### Criando a primeira loja e o primeiro usuário

O sistema não tem cadastro público — a primeira loja e o primeiro administrador
são criados por script:

```bash
poetry run python - <<'PY'
import asyncio
from app.core.security import hash_password
from app.database import session_scope
from app.models import Store, User
from app.utils.constants import RetailType, ToneOfVoice, UserRole

async def main():
    async with session_scope() as session:
        store = Store(
            name="Minha Loja",
            slug="minha-loja",
            agent_name="Sofia",
            retail_type=RetailType.FASHION,
            target_audience="mulheres de 25 a 40 anos",
            tone_of_voice=ToneOfVoice.FRIENDLY,
            differentiator="entrega em 24h na capital",
            whatsapp_number="5511999998888",
        )
        session.add(store)
        await session.flush()
        session.add(User(
            store_id=store.id,
            email="admin@minhaloja.com.br",
            full_name="Administrador",
            hashed_password=hash_password("TroqueEstaSenha123"),
            role=UserRole.ADMIN,
        ))
        print("Loja criada:", store.slug)

asyncio.run(main())
PY
```

Depois, autentique-se:

```bash
curl -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@minhaloja.com.br","password":"TroqueEstaSenha123"}'
```

---

## Configuração da loja

O comportamento do agente é **dados, não código**. O system prompt é montado a
cada mensagem a partir da configuração da loja — trocar de nicho ou de tom de
voz é um `PUT /api/v1/store/config`, sem deploy:

```json
{
  "agent_name": "Sofia",
  "retail_type": "fashion",
  "target_audience": "mulheres de 25 a 40 anos que valorizam conforto",
  "tone_of_voice": "friendly",
  "differentiator": "entrega em 24h na capital e troca grátis",
  "exchange_policy": "Trocas em até 30 dias com a etiqueta.",
  "payment_methods": {"pix": true, "credit_card": true, "boleto": true, "max_installments": 6},
  "shipping_rules": {"free_shipping_threshold": 299.0, "default_days": 5, "origin_zipcode": "01310100"},
  "business_hours": {"monday": {"open": "09:00", "close": "18:00"}, "sunday": null},
  "max_bot_messages_before_human": 25,
  "custom_instructions": "Sempre ofereça o cartão fidelidade no fechamento."
}
```

Segmentos suportados (`retail_type`), cada um com orientações próprias no
prompt: `fashion`, `electronics`, `grocery`, `furniture`, `beauty`, `pet`,
`pharmacy`, `general`.

Tons de voz (`tone_of_voice`): `friendly`, `formal`, `casual`, `exclusive`,
`playful`.

---

## Endpoints

Documentação completa e interativa em `/docs` (OpenAPI 3.1).

### Webhooks (públicos, com assinatura)

| Método | Rota | Descrição |
| --- | --- | --- |
| `POST` | `/api/v1/webhook/whatsapp` | Recebe mensagens |
| `POST` | `/api/v1/webhook/payment` | Notificações de pagamento |
| `POST` | `/api/v1/webhook/shipping` | Atualizações de entrega |

### Autenticação

| Método | Rota | Papel |
| --- | --- | --- |
| `POST` | `/api/v1/auth/login` | público |
| `POST` | `/api/v1/auth/refresh` | público |
| `GET` | `/api/v1/auth/me` | qualquer |
| `GET/POST/PUT` | `/api/v1/auth/users` | admin |

### Administração

| Método | Rota | Papel mínimo |
| --- | --- | --- |
| `GET` | `/api/v1/admin/dashboard` | readonly |
| `GET` | `/api/v1/admin/conversations` | readonly |
| `GET` | `/api/v1/admin/conversations/{id}` | readonly |
| `POST` | `/api/v1/admin/conversations/{id}/takeover` | attendant |
| `POST` | `/api/v1/admin/conversations/{id}/release` | attendant |
| `POST` | `/api/v1/admin/conversations/{id}/messages` | attendant |
| `DELETE` | `/api/v1/admin/conversations/{id}` | attendant |
| `GET` | `/api/v1/admin/handoff-queue` | readonly |
| `POST` | `/api/v1/admin/handoff-queue/{id}/assign` | attendant |
| `POST` | `/api/v1/admin/handoff-queue/{id}/resolve` | attendant |
| `GET/PUT` | `/api/v1/admin/customers` | readonly / attendant |
| `GET` | `/api/v1/admin/analytics/sales` | readonly |
| `GET` | `/api/v1/admin/analytics/funnel` | readonly |
| `GET` | `/api/v1/admin/analytics/performance` | readonly |
| `GET` | `/api/v1/admin/analytics/segments` | manager |

### Catálogo e pedidos

| Método | Rota | Papel mínimo |
| --- | --- | --- |
| `GET` | `/api/v1/catalog/products` | readonly |
| `POST/PUT/DELETE` | `/api/v1/catalog/products[/{id}]` | manager |
| `POST` | `/api/v1/catalog/products/stock` | manager |
| `GET` | `/api/v1/orders` | readonly |
| `POST/PUT` | `/api/v1/orders[/{id}]` | attendant |
| `POST` | `/api/v1/orders/{id}/items` | attendant |
| `POST` | `/api/v1/orders/{id}/coupon` | attendant |
| `POST` | `/api/v1/orders/{id}/shipping` | attendant |
| `POST` | `/api/v1/orders/{id}/payment` | attendant |
| `POST` | `/api/v1/orders/{id}/tracking` | manager |
| `DELETE` | `/api/v1/orders/{id}` | manager |

### Loja e saúde

| Método | Rota | Descrição |
| --- | --- | --- |
| `GET/PUT` | `/api/v1/store/config` | readonly / admin |
| `GET` | `/health` | liveness (não toca dependências) |
| `GET` | `/health/ready` | readiness (banco + Redis) |
| `GET` | `/health/db`, `/health/redis`, `/health/llm` | diagnóstico |
| `GET` | `/health/circuits` | estado dos circuit breakers |
| `GET` | `/metrics` | métricas Prometheus |

---

## Testes

```bash
# Suíte completa (726 testes, cobertura mínima de 80% imposta pelo pytest.ini)
poetry run pytest

# Só os testes unitários (rápidos, sem dependências externas)
poetry run pytest -m unit

# Só os de integração
poetry run pytest -m integration

# Um arquivo específico, sem cobertura
poetry run pytest tests/unit/test_fsm.py -v --no-cov
```

Por padrão a suíte roda sobre **SQLite em memória** — não é preciso subir nada.
Para rodar contra PostgreSQL (recomendado antes de um release, já que a busca
full-text e o `FOR UPDATE` só existem lá):

```bash
docker compose up -d postgres
export TEST_DATABASE_URL="postgresql+asyncpg://sales:sales@localhost:5432/sales_agent_test"
poetry run pytest
```

### O que é coberto

| Suíte | Foco |
| --- | --- |
| `tests/unit/test_fsm.py` | Todas as transições válidas e inválidas da FSM |
| `tests/unit/test_nlp.py` | Intenção, entidades, sentimento, idioma |
| `tests/unit/test_catalog.py` | Busca, filtros, reserva e baixa de estoque |
| `tests/unit/test_orders.py` | Totais, cupons, ciclo de vida do pedido |
| `tests/unit/test_security.py` | Senha, JWT, AES-256, webhooks, prompt injection, RBAC |
| `tests/unit/test_prompts.py` | Montagem do prompt e parsing das respostas do LLM |
| `tests/unit/test_llm_service.py` | Retry, fallback de modelo, cache, circuit breaker |
| `tests/unit/test_external_clients.py` | WhatsApp, pagamento e frete via `MockTransport` |
| `tests/unit/test_handoff.py` | Todos os gatilhos de escalonamento |
| `tests/unit/test_analytics.py` | Funil, vendas, performance, RFM |
| `tests/integration/test_conversation_flow.py` | Webhook → LLM → resposta, concorrência |
| `tests/integration/test_purchase_flow.py` | Compra ponta a ponta |
| `tests/integration/test_api.py` | Endpoints HTTP, RBAC, LGPD, erros |
| `tests/integration/test_celery_tasks.py` | Tasks agendadas contra banco real |

Lint e tipagem:

```bash
poetry run ruff check app tests
poetry run black --check app tests
poetry run mypy app
```

---

## Deploy

### Kubernetes

Os manifests em `k8s/` cobrem um ambiente de produção completo:

```bash
kubectl apply -f k8s/00-namespace.yaml
# Substitua os REPLACE_ME por segredos reais (ou use External Secrets):
kubectl apply -f k8s/01-config.yaml
kubectl apply -f k8s/02-postgres.yaml
kubectl apply -f k8s/03-redis.yaml
kubectl apply -f k8s/07-evolution.yaml
kubectl apply -f k8s/04-app.yaml     # inclui o Job de migração
kubectl apply -f k8s/05-celery.yaml
kubectl apply -f k8s/06-ingress.yaml
```

| Recurso | Configuração |
| --- | --- |
| API | Deployment, 3 réplicas, HPA 2–10 pods (CPU 70% / memória 80%) |
| Rollout | `maxUnavailable: 0` + `preStop sleep 10` → deploy sem 502 |
| PostgreSQL | StatefulSet com PVC de 50 Gi e CronJob de backup diário (retenção 14 dias) |
| Redis | StatefulSet com AOF e `allkeys-lru` |
| evolution-api | StatefulSet — a sessão do WhatsApp precisa sobreviver ao restart |
| Celery | worker com HPA 2–8; beat como singleton (`replicas: 1`, `Recreate`) |
| Ingress | NGINX + cert-manager (Let's Encrypt), HSTS e rate limit de borda |
| Rede | NetworkPolicy restringindo entrada ao Ingress e saída ao necessário |
| Probes | `startupProbe`, `livenessProbe` em `/health`, `readinessProbe` em `/health/ready` |

### CI/CD

`.github/workflows/ci-cd.yml`:

```
lint (ruff, black, mypy) ─┐
                          ├─▶ build (Docker → GHCR) ─▶ deploy staging
testes (cobertura > 80%) ─┘                              │
security (pip-audit, bandit)                             ▼
                                            testes de integração em staging
                                                         │
                                                         ▼
                                          deploy produção (trigger manual)
                                          + rollback automático em falha
```

---

## Segurança e LGPD

| Controle | Implementação |
| --- | --- |
| Criptografia em repouso | AES-256-GCM em CPF e e-mail; HMAC-SHA256 para busca sem decriptar |
| Dados de cartão | Nunca trafegam pela aplicação — só o `card_token` do provedor |
| Logs | Scrubbing automático de senha, token, cartão, CPF (`app/core/logging.py`) |
| Autenticação | JWT (access + refresh), bcrypt com pré-hash SHA-256 |
| RBAC | `admin > manager > attendant > readonly`, checado por dependência |
| Rate limit | 20 req/min por IP, 20 msg/min por telefone, 20 envios/min por destinatário |
| Webhooks | HMAC-SHA256 (WhatsApp/frete) e manifesto assinado (MercadoPago) |
| Prompt injection | 15 padrões bloqueados, entrada higienizada antes do LLM |
| HTTPS | Redirect + HSTS quando `FORCE_HTTPS=true` |
| Segredos | Só via ambiente; a config recusa subir com placeholders em produção |
| Cabeçalhos | `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy` |

### LGPD

- **Portabilidade (art. 18, V)**: `GET /api/v1/admin/customers/{id}/lgpd/export`
  devolve cadastro, conversas, mensagens e pedidos do titular.
- **Eliminação (art. 18, VI)**: `DELETE /api/v1/admin/customers/{id}/lgpd?confirm=true`
  anonimiza os identificadores pessoais. Os pedidos são preservados por
  obrigação fiscal, mas sem vínculo com dados que identifiquem a pessoa.
- **Opt-out**: `opted_out` bloqueia todas as mensagens ativas (follow-up,
  lembretes, avaliação).

---

## Observabilidade

**Logs JSON estruturados** em todos os serviços, com `request_id` e `store_id`
propagados por contextvars — dá para correlacionar uma requisição HTTP com todas
as chamadas de serviço que ela originou:

```json
{"timestamp":"2026-03-12T14:23:11+00:00","level":"INFO","logger":"app.services.conversation_service",
 "message":"Estado da conversa alterado","request_id":"5f3c…","store_id":"9a1b…",
 "context":{"de":"greeting","para":"need_identification"}}
```

**Métricas Prometheus** em `/metrics`: `http_requests_total` e
`http_request_duration_seconds` rotulados pelo *template* da rota (não pela URL
concreta, para não explodir a cardinalidade).

**Alertas** em `prometheus/alerts.yml`: API fora do ar, taxa de 5xx acima de 5%,
P95 acima de 5 s, webhooks falhando e — o mais importante para o negócio —
**nenhuma mensagem recebida em 30 minutos**, que costuma indicar instância do
WhatsApp desconectada.

**Sentry** é ativado automaticamente quando `SENTRY_DSN` está configurado, com
`send_default_pii=False`.

---

## Decisões de arquitetura

As decisões estruturais estão documentadas em [`docs/adr/`](docs/adr/):

| ADR | Decisão |
| --- | --- |
| [001](docs/adr/001-fsm-para-controle-da-conversa.md) | FSM explícita em vez de deixar o LLM controlar o fluxo |
| [002](docs/adr/002-carrinho-em-jsonb.md) | Carrinho em JSONB na conversa, não em tabela normalizada |
| [003](docs/adr/003-resiliencia-do-llm.md) | Cinco camadas de fallback para o LLM |
| [004](docs/adr/004-multi-tenant-por-store-id.md) | Multi-tenant por coluna, não por schema ou banco |
| [005](docs/adr/005-reserva-temporaria-de-estoque.md) | Reserva temporária com trava de linha |

---

## Estrutura do projeto

```
whatsapp-sales-agent/
├── app/
│   ├── main.py                  # FastAPI: lifespan, middlewares, handlers de erro
│   ├── config.py                # Pydantic Settings com validação de produção
│   ├── database.py              # Engine async, sessões, Redis
│   ├── api/
│   │   ├── deps.py              # Injeção de DB, Redis, serviços, RBAC
│   │   └── v1/                  # webhook, auth, admin, catalog, orders, store, health
│   ├── core/
│   │   ├── security.py          # JWT, AES-256-GCM, rate limit, sanitização
│   │   ├── circuit_breaker.py   # Circuit breaker assíncrono
│   │   ├── exceptions.py        # Hierarquia de exceções de domínio
│   │   ├── logging.py           # loguru + JSON + scrubbing
│   │   └── middleware.py        # request ID, logging, CORS, rate limit, headers
│   ├── models/                  # SQLAlchemy 2.0 (store, product, customer,
│   │                            #  conversation, message, order, analytics, handoff)
│   ├── schemas/                 # Pydantic v2
│   ├── services/                # Regras de negócio (10 serviços)
│   ├── prompts/                 # system_prompt, intent_classifier, response_parser
│   ├── tasks/                   # Celery app + tasks
│   ├── templates/               # Mensagens Jinja2 + painel HTML
│   └── utils/                   # constants, validators, formatters, helpers
├── alembic/                     # Migrações
├── tests/                       # unit/ + integration/ + conftest.py
├── docker/                      # Dockerfile.dev, entrypoint.sh
├── k8s/                         # 8 manifests de produção
├── prometheus/                  # config + alertas
├── docs/adr/                    # Decisões de arquitetura
├── docker-compose.yml
├── Dockerfile
└── pyproject.toml
```

---

## Licença

MIT.
