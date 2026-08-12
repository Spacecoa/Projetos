# App de Investimentos

Aplicativo desktop em Python (Tkinter + SQLite) para acompanhar carteira de investimentos e calcular lucro/prejuízo por ativo.

## Funcionalidades

- Lista de investimentos com valor investido e valor atual
- Cálculo de lucro/prejuízo acumulado por ativo, persistido em SQLite (`investimentos.db`)
- Atualização de valor atual e total investido em tempo real na interface

## Como executar

```bash
python3 app_investimentos.py
```

Requer apenas a biblioteca padrão do Python (`tkinter`, `sqlite3`). O banco `investimentos.db` é criado automaticamente na primeira execução.
