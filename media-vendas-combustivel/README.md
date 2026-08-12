# Média de Vendas de Combustível

Aplicativo desktop em Python (Tkinter + SQLite) para registrar vendas de combustível por funcionário e calcular o mix percentual de produtos aditivados.

## Funcionalidades

- Cadastro de funcionário com vendas de gasolina comum/aditivada e etanol comum/aditivado
- Persistência em SQLite (`combustivel.db`)
- Tabela com cálculo automático do MIX (% de aditivado) para gasolina e etanol

## Como executar

```bash
python3 media_vendas_combustivel.py
```

Requer apenas a biblioteca padrão do Python (`tkinter`, `sqlite3`). O banco `combustivel.db` é criado automaticamente na primeira execução.

## Ver também

Protótipo em terminal que originou este projeto: [`coleta-dados-gasolina`](../coleta-dados-gasolina/).
