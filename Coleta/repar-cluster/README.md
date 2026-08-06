# Ingestão Sentinel — REPAR + bases (Araucária/PR)

Pipeline de apoio à decisão para monitoramento de **degradação ambiental** no envelope público do cluster REPAR e bases vizinhas.

## Uso

```bash
pip install -r requirements.txt
python3 ingest_sentinel.py
```

## Saídas (`data/`)

| Artefato | Conteúdo |
|----------|----------|
| `catalog/sentinel2_l2a.json` | Cenas S2 (nuvem &lt; 40%) — 12 meses |
| `catalog/sentinel1_grd.json` | Cenas S1 GRD — backup nuvem |
| `thumbnails/T0_*.jpg` / `T1_*.jpg` | Previews do par temporal |
| `manifest.json` | Metadados + hashes SHA-256 |
| `boletim_ingestao.md` | Boletim operacional |

## Conformidade

- Finalidade: degradação ambiental (uso civil).
- Sem identificação de pessoas/veículos.
- Alertas 🟠/🔴 exigem validação humana (HITL).
- Envelope público ≠ polígono oficial de unidades de processo.
