# App de Tarefas com Blockchain

Aplicativo desktop em Python (PyQt5) de gerenciamento de tarefas que registra cada tarefa concluída em uma blockchain própria e recompensa o usuário com "TaskCoins".

## Funcionalidades

- Adicionar tarefas com data e hora (com validação de formato)
- Marcar tarefas como realizadas via checkbox
- Cada tarefa concluída vira um bloco na cadeia (hash SHA-256 encadeado)
- Saldo de TaskCoins e histórico de transações
- Alerta quando chega a hora de uma tarefa

## Como executar

```bash
pip install PyQt5
python3 app_tarefas_blockchain.py
```

## Estrutura do código

| Classe | Responsabilidade |
|--------|------------------|
| `Block` / `Blockchain` | Cadeia de blocos com hash SHA-256 |
| `Transaction` | Transações de TaskCoin |
| `MainWindow` | Interface principal (PyQt5) |
| `BlockchainWidget` | Visualização da cadeia |
