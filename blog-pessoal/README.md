# Blog Pessoal

Blog estático em HTML + JavaScript puro, com criação de postagens no navegador.

## Arquivos

| Arquivo | Descrição |
|---------|-----------|
| `index.html` | Página principal com formulário de nova postagem e lista de posts |
| `app.js` | Lógica de criação e exibição de postagens |
| `diagrama-funil-inbound.drawio` | Diagrama de funil de inbound marketing (Attract → Convert → Close → Delight) — abrir no [diagrams.net](https://app.diagrams.net/) |

## Como executar

Abra o `index.html` no navegador, ou sirva localmente:

```bash
python3 -m http.server 8000
# http://localhost:8000
```

> Nota: o `index.html` referencia `style2.css` e páginas de `login.html`/`cadastro.html` que ainda não foram criadas.
