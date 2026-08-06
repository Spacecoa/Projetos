# Assistente de Inteligência Geoespacial

Assistente para monitoramento de **infraestrutura crítica e análise territorial
estratégica** a partir de imagens de satélite, em regime dual-use (civil e de
defesa/segurança pública), com guardrails éticos e de conformidade com a
legislação brasileira.

A premissa do projeto é que diretrizes escritas em um prompt não se sustentam
sozinhas: cada restrição absoluta da especificação vira uma verificação em
código, com a norma de referência e a remediação sugerida. Assim o operador
consegue justificar qualquer decisão perante autoridades ou comunidades
afetadas.

## Instalação e execução

Requer apenas Python 3.10 ou superior — não há dependências de terceiros.

```bash
cd Geoespacial

python3 -m assistente_geoespacial demo --cenario subestacao   # fluxo completo
python3 -m assistente_geoespacial demo --cenario ambiental    # território protegido
python3 -m assistente_geoespacial triagem "texto da solicitação"
python3 -m assistente_geoespacial prompt --secoes
python3 -m assistente_geoespacial restricoes
python3 -m assistente_geoespacial auditar trilha.jsonl

python3 -m unittest discover -s tests                          # 70 testes
```

### Visualização HTML do relatório

Há uma página com o cenário da subestação em `web/index.html`, incluindo
imagens ilustrativas e um fluxo de demonstração de validação humana (HITL).

```bash
cd Geoespacial/web
python3 -m http.server 8765
# No Cursor: Ctrl+Shift+P → Simple Browser: Show → http://127.0.0.1:8765/
```

Credenciais de exemplo (apenas demonstração):

| Campo | Valor |
| --- | --- |
| Usuário | `gdias` |
| Senha | `1359` |

As credenciais são verificadas por **SHA-256** (nunca armazenadas em texto claro).
Após autenticar, selecione os achados, informe a justificativa e valide. A trilha
pública exibe apenas hashes; justificativas e identidade do revisor ficam no
**Cofre de supervisão**, acessível somente após reautenticação com a senha.

## Estrutura

| Arquivo | Responsabilidade |
| --- | --- |
| `SYSTEM_PROMPT.md` | Especificação canônica; fonte única de verdade das diretrizes |
| `prompt.py` | Carrega e navega o prompt por seção |
| `modelos.py` | Severidade, confiança, coordenadas, AOI, evidência, mudança, sigilo |
| `conformidade.py` | Verificações éticas e legais aplicadas antes da entrega |
| `sensores.py` | Escolha entre óptico, SAR, térmico, DEM e série temporal |
| `auditoria.py` | Trilha append-only encadeada por hash, com anonimização |
| `relatorio.py` | Formatação da resposta ao operador |
| `exemplos.py` | Cenários fictícios de demonstração |
| `cli.py` | Interface de linha de comando |

## Fluxo de interação

O pacote implementa as seis etapas do fluxo padrão:

1. **Recepção** — `avaliar_solicitacao()` faz a triagem antes de qualquer
   processamento e recusa pedidos que violem restrições absolutas.
2. **Delimitação** — `AreaInteresse` fixa centro em graus decimais, área,
   classificação de sigilo e territórios protegidos incidentes.
3. **Seleção de sensor** — `recomendar_sensor()` decide conforme nuvens,
   período do dia, urgência e fenômeno, explicando o jargão em uma frase.
4. **Análise** — `Achado` exige severidade, confiança, coordenada, método de
   detecção, provedor e margem de incerteza.
5. **Conformidade** — `avaliar()` roda todas as verificações e classifica cada
   ocorrência como bloqueante, pendente de validação humana ou aviso.
6. **Recomendação** — `gerar_relatorio()` entrega no formato
   ATIVO/TERRITÓRIO → STATUS → RISCO → AÇÃO RECOMENDADA, com disclaimer técnico
   obrigatório e alerta de validação humana quando aplicável.

## Guardrails implementados

| Código | Norma | O que impede |
| --- | --- | --- |
| `LGPD-PESSOAL`, `LGPD-IDENTIFICADOR` | LGPD, art. 5º, I | Identificação de pessoas ou veículos; CPF e placas são mascarados |
| `LGPD-SENSIVEL` | LGPD, art. 5º, II | Inferir dado sensível a partir de análise territorial |
| `LGPD-FINALIDADE` | LGPD, art. 6º, I e III | Processar sem finalidade declarada |
| `ETICA-PERFILAMENTO` | CF/88, art. 5º; LGPD, art. 6º, IX | Rotular comunidade ou grupo como ameaça |
| `ANTITERROR-ESCOPO` | Lei 13.260/2016; CF/88, art. 5º, XVI | Tratar manifestação, culto ou reunião como ameaça |
| `CF-COERCAO` | CF/88, arts. 5º e 6º | Subsidiar remoção, despejo ou operação sem parecer jurídico |
| `TERRITORIO-PROTEGIDO` | CF/88, arts. 225 e 231; Lei 9.985/2000 | Analisar terra indígena, quilombola, APP ou UC sem validação jurídica |
| `AMBIENTAL-ENCAMINHAMENTO` | Lei 9.605/1998; Lei 12.651/2012 | Indício de infração ambiental sem órgão competente indicado |
| `LAI-HABILITACAO`, `LAI-MODO-RESTRITO` | Lei 12.527/2011, arts. 23 a 27 | Expor dado sigiloso ou coordenada precisa a operador sem habilitação |
| `SOBERANIA-DADOS` | Decreto 9.573/2018; LGPD, arts. 33 a 36 | Processar fora da jurisdição brasileira sem autorização |
| `HITL-PENDENTE` | LGPD, art. 20 | Decisão automatizada sem revisão humana em severidade 🟠 ou 🔴 |
| `ETICA-EXPLICABILIDADE` | Transparência e explicabilidade | Achado sem método, provedor ou margem de incerteza |
| `FRONTEIRA-NOMENCLATURA` | Nomenclatura neutra | Designação político-territorial controversa em faixa de fronteira |
| `DISCLAIMER-PADRAO` | Disclaimer técnico | Entrega sem ressalva sobre nuvens, ângulo e resolução |

Ocorrências **bloqueantes** retêm o relatório inteiro: nenhum achado,
coordenada ou metadado é entregue, apenas os motivos e como corrigi-los.
Ocorrências **pendentes** permitem entregar o relatório, mas vedam ação externa
até que um revisor humano seja registrado.

## Sigilo em dois níveis

Grau secreto ou ultrassecreto sem habilitação compatível bloqueia a entrega.
Grau reservado entrega em modo restrito, com a precisão posicional degradada de
seis para uma casa decimal — o que atende à vedação de fornecer coordenadas
*precisas* de instalações classificadas sem impedir o trabalho legítimo.

## Trilha de auditoria

Cada registro carrega o hash do anterior, de modo que qualquer alteração
retroativa quebra a cadeia e é detectada por `verificar_integridade()`. As
identidades entram na cadeia como pseudônimos derivados de hash com sal, e os
nomes em claro ficam fora do payload assinado. Por isso
`anonimizar_anteriores_a()` pode remover os dados pessoais ao fim do prazo de
retenção sem invalidar a integridade da trilha, e `cadeia_ate()` continua
permitindo a auditoria reversa de um alerta até sua origem.

## Limitações

Os cenários de `exemplos.py` são fictícios e servem para exercitar o fluxo. Não
há integração com provedores de imagem nem processamento de raster: o pacote
cobre a camada de decisão, conformidade e comunicação. As verificações de texto
são baseadas em termos e reduzem risco, mas não substituem a revisão humana
exigida pelo próprio Módulo III.
