# REPAR Cluster — Ingestão Sentinel (Araucária/PR)

Pipeline de apoio à decisão para monitoramento de **degradação ambiental** no envelope público do cluster REPAR e bases vizinhas.

> Projeto maduro deste repositório: ingestão Sentinel-1/2, NDVI e change detection.

## Uso

```bash
pip install -r requirements.txt
python3 ingest_sentinel.py
python3 analyze_ndvi_change.py
```

## Saídas (`data/`)

| Artefato | Conteúdo |
|----------|----------|
| `catalog/sentinel2_l2a.json` | Cenas S2 (nuvem < 40%) — 12 meses |
| `catalog/sentinel1_grd.json` | Cenas S1 GRD — backup nuvem |
| `thumbnails/T0_*.jpg` / `T1_*.jpg` | Previews do par temporal |
| `manifest.json` | Metadados + hashes SHA-256 |
| `boletim_ingestao.md` | Boletim de ingestão |
| `analise/ndvi_*.tif` / `delta_ndvi.tif` | NDVI T0/T1 e ΔNDVI |
| `analise/change_classes.tif` | Classes de mudança |
| `boletim_analitico.md` | Boletim NDVI + change detection |

## Conformidade

- Finalidade: degradação ambiental (uso civil).
- Sem identificação de pessoas/veículos.
- Alertas 🟠/🔴 exigem validação humana (HITL).
- Envelope público ≠ polígono oficial de unidades de processo.
