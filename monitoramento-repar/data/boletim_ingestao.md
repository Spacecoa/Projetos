# Boletim de ingestão — REPAR + bases (Araucária/PR)

**ATIVO / TERRITÓRIO:** REPAR + bases vizinhas — envelope público  
**STATUS:** 🟡 Atenção — monitoramento  
**CONFIANÇA:** Média (catálogo OK; análise espectral pendente)  
**RISCO:** Indeterminado nesta etapa (sem detecção de mudança ainda)

## Ingestão

| Sensor | Cenas | Papel |
|--------|------:|-------|
| Sentinel-2 L2A (nuvem < 40%) | 33 | Óptica principal |
| Sentinel-1 GRD | 92 | Backup nuvem / umidade |

### Par temporal sugerido

| | ID | Data | Nuvem % |
|---|----|------|--------:|
| T0 | S2A_22JFS_20250813_0_L2A | 2025-08-13 | 0.001863 |
| T1 | S2A_22JFS_20260719_0_L2A | 2026-07-19 | 0.001652 |

### Cobertura mensal Sentinel-2
{"2025-08": 2, "2025-09": 2, "2025-10": 2, "2025-11": 3, "2025-12": 3, "2026-01": 3, "2026-02": 3, "2026-03": 1, "2026-04": 5, "2026-05": 1, "2026-06": 2, "2026-07": 5, "2026-08": 1}

### Cobertura mensal Sentinel-1
{"2025-08": 6, "2025-09": 5, "2025-10": 8, "2025-11": 6, "2025-12": 8, "2026-01": 6, "2026-02": 6, "2026-03": 7, "2026-04": 9, "2026-05": 13, "2026-06": 9, "2026-07": 8, "2026-08": 1}

## AÇÃO RECOMENDADA
Processar NDVI / detecção de mudança no envelope com T0→T1; preencher lacunas ópticas com S1; **validação humana** antes de qualquer alerta 🟠/🔴.

## Conformidade
- Finalidade legítima: degradação ambiental.
- Sem identificação de pessoas ou comunidades.
- HITL obrigatório para ação externa.
- Suspeita de infração → IBAMA / IAT-PR.

## Limitações técnicas
Nuvens, ângulo, resolução; envelope público ≠ polígono oficial; previews ≠ análise espectral completa.
Manifest SHA-256: `0de26963c2764e13337ed0f35cd86c82036a7f97cd071741b6dd357f4e14f7ab`
