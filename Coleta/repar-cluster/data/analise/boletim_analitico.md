# Boletim analítico — NDVI + change detection

**ATIVO / TERRITÓRIO:** REPAR + bases vizinhas — Araucária/PR  
**STATUS:** 🟡 Atenção — monitoramento  
**CONFIANÇA:** Média  
**HITL:** Supervisão rotineira; validar hotspots antes de escalar

## RISCO
Perda vegetação (ΔNDVI≤-0.15): 460.51 ha (severa ≤-0.25: 164.76 ha); ΔNDVI médio=0.0360

**Nota:** Perdas localizadas em mosaico urbano-industrial-agrícola podem refletir colheita, manejo ou obras — não equivalem automaticamente a dano ambiental da instalação. Exige-se interpretação humana dos hotspots. Saldo NDVI do envelope positivo; monitorar clusters de perda.

## Comparação temporal

| | Estado anterior (T0) | Estado atual (T1) | Magnitude | Tempo |
|---|---------------------|-------------------|-----------|-------|
| NDVI médio (máscara válida) | 0.4487 | 0.4847 | Δ=0.0360 | ~11 meses |
| Perda moderada (ha) | — | — | 295.75 ha | 13/08/2025 → 19/07/2026 |
| Perda severa (ha) | — | — | 164.76 ha | idem |
| Ganho vegetação (ha) | — | — | 1374.11 ha | idem |
| Área válida analisada | — | — | 11276.48 ha | — |

Par: `S2A_22JFS_20250813_0_L2A` → `S2A_22JFS_20260719_0_L2A`

## Lacunas ópticas → Sentinel-1

| Mês | Cenas S2 | Cenas S1 | Ação |
|-----|--------:|--------:|------|
| 2026-03 | 1 | 7 | Usar Sentinel-1 (backscatter VV/VH) como backup neste mês |
| 2026-05 | 1 | 13 | Usar Sentinel-1 (backscatter VV/VH) como backup neste mês |
| 2026-08 | 1 | 1 | Usar Sentinel-1 (backscatter VV/VH) como backup neste mês |


## Método (explicabilidade)
- Sensor: Sentinel-2 L2A (bandas Red/NIR) + máscara SCL.
- Algoritmo: NDVI e ΔNDVI pixel a pixel (10 m); classes por limiares -0.15/-0.25/0.15.
- Backup: Sentinel-1 GRD nos meses com ≤1 cena óptica útil.
- Margem de incerteza: nuvens residuais, fenologia, resolução, envelope público.

## AÇÃO RECOMENDADA
Manter monitoramento e revisão humana dos hotspots no delta_ndvi (~460.5 ha de perda espectral; severa 164.8 ha). Confrontar com ciclo agrícola e obras. Usar Sentinel-1 nos meses de lacuna óptica. Nenhuma ação coercitiva indicada sem validação humana.

## Conformidade
- Sem identificação de pessoas/comunidades.
- Sem decisão automatizada com efeito jurídico.
- Suspeita de infração ambiental → IBAMA / IAT-PR **após** validação humana.

## Disclaimer técnico
Previews RGB ≠ análise espectral. Esta etapa usou bandas Red/NIR (NDVI).  
Nuvens, ângulo de visada e resolução limitam conclusões; resultados são **indícios** (“observa-se padrão compatível com”), não prova absoluta.
