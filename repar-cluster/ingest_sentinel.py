#!/usr/bin/env python3
"""
Ingestão de catálogo Sentinel-2 L2A + Sentinel-1 GRD
AOI: envelope público REPAR + bases vizinhas (Araucária/PR).

Fonte STAC: Earth Search (Element84) — dados abertos Copernicus.
Uso: apoio à decisão ambiental; sem identificação de pessoas;
alertas 🟠/🔴 exigem validação humana.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import requests

# Envelope territorial público (bbox OSM REPAR expandido ~3–4 km para bases vizinhas).
# Não inclui coordenadas de unidades internas de processo.
BBOX = [-49.410, -25.618, -49.307, -25.522]  # W, S, E, N
DATETIME_RANGE = "2025-08-06T00:00:00Z/2026-08-06T23:59:59Z"
STAC_SEARCH = "https://earth-search.aws.element84.com/v1/search"
S2_CLOUD_MAX = 40.0
OUT_DIR = Path(__file__).resolve().parent / "data"

USER_AGENT = "repar-cluster-ingest/1.0 (environmental monitoring; human-in-the-loop)"


def _get(url: str, dest: Path) -> None:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=120) as resp, open(dest, "wb") as fh:
        fh.write(resp.read())


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def stac_search_all(collections: list[str], query: dict | None = None) -> list[dict]:
    features: list[dict] = []
    body: dict[str, Any] = {
        "collections": collections,
        "bbox": BBOX,
        "datetime": DATETIME_RANGE,
        "limit": 200,
    }
    if query:
        body["query"] = query

    url = STAC_SEARCH
    payload: dict[str, Any] | None = body
    while url:
        if payload is not None:
            r = requests.post(url, json=payload, timeout=90, headers={"User-Agent": USER_AGENT})
        else:
            r = requests.get(url, timeout=90, headers={"User-Agent": USER_AGENT})
        r.raise_for_status()
        data = r.json()
        features.extend(data.get("features", []))
        next_link = next((l for l in data.get("links", []) if l.get("rel") == "next"), None)
        if next_link:
            url = next_link["href"]
            payload = next_link.get("body")
            if next_link.get("method", "GET").upper() == "GET":
                payload = None
        else:
            break
    return features


def slim_feature(f: dict) -> dict:
    props = f.get("properties", {})
    assets = f.get("assets", {})
    keep_assets = {}
    for key in ("thumbnail", "visual", "vv", "vh", "schema"):
        if key in assets:
            a = assets[key]
            keep_assets[key] = {
                "href": a.get("href"),
                "type": a.get("type"),
                "roles": a.get("roles"),
            }
    return {
        "id": f.get("id"),
        "collection": f.get("collection"),
        "datetime": props.get("datetime"),
        "eo:cloud_cover": props.get("eo:cloud_cover"),
        "platform": props.get("platform"),
        "instruments": props.get("instruments"),
        "bbox": f.get("bbox"),
        "geometry": f.get("geometry"),
        "assets": keep_assets,
    }


def monthly_best_s2(features: list[dict]) -> list[dict]:
    by_month: dict[str, list[dict]] = defaultdict(list)
    for f in features:
        dt = (f.get("datetime") or "")[:7]
        if dt:
            by_month[dt].append(f)
    best = []
    for month in sorted(by_month):
        ranked = sorted(
            by_month[month],
            key=lambda x: (x.get("eo:cloud_cover") is None, x.get("eo:cloud_cover", 999)),
        )
        best.append(ranked[0])
    return best


def pick_t0_t1(features: list[dict]) -> tuple[dict | None, dict | None]:
    ranked = sorted(
        features,
        key=lambda x: (x.get("eo:cloud_cover") is None, x.get("eo:cloud_cover", 999)),
    )
    if not ranked:
        return None, None
    # T0: melhor cena no primeiro terço da série; T1: melhor no último terço
    dates = sorted(features, key=lambda x: x.get("datetime") or "")
    n = len(dates)
    early = dates[: max(1, n // 3)]
    late = dates[-(max(1, n // 3)) :]
    t0 = min(early, key=lambda x: x.get("eo:cloud_cover", 999))
    t1 = min(late, key=lambda x: x.get("eo:cloud_cover", 999))
    return t0, t1


def write_json(path: Path, obj: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    path.write_text(text, encoding="utf-8")
    return sha256_file(path)


def main() -> int:
    started = datetime.now(timezone.utc).isoformat()
    catalog_dir = OUT_DIR / "catalog"
    thumbs_dir = OUT_DIR / "thumbnails"
    catalog_dir.mkdir(parents=True, exist_ok=True)
    thumbs_dir.mkdir(parents=True, exist_ok=True)

    print("=== Ingestão REPAR + bases — Araucária/PR ===")
    print(f"BBOX {BBOX}")
    print(f"Período {DATETIME_RANGE}")

    s2_raw = stac_search_all(
        ["sentinel-2-l2a"],
        query={"eo:cloud_cover": {"lt": S2_CLOUD_MAX}},
    )
    s1_raw = stac_search_all(["sentinel-1-grd"])

    s2 = [slim_feature(f) for f in s2_raw]
    s1 = [slim_feature(f) for f in s1_raw]

    s2_hash = write_json(
        catalog_dir / "sentinel2_l2a.json",
        {
            "aoi": "REPAR + bases vizinhas (envelope público)",
            "municipio": "Araucária/PR",
            "bbox": BBOX,
            "datetime": DATETIME_RANGE,
            "cloud_cover_max": S2_CLOUD_MAX,
            "source": STAC_SEARCH,
            "count": len(s2),
            "features": s2,
        },
    )
    s1_hash = write_json(
        catalog_dir / "sentinel1_grd.json",
        {
            "aoi": "REPAR + bases vizinhas (envelope público)",
            "municipio": "Araucária/PR",
            "bbox": BBOX,
            "datetime": DATETIME_RANGE,
            "source": STAC_SEARCH,
            "count": len(s1),
            "features": s1,
            "papel": "backup sob nuvem / umidade",
        },
    )

    s2_months = Counter((f.get("datetime") or "")[:7] for f in s2)
    s1_months = Counter((f.get("datetime") or "")[:7] for f in s1)
    best_monthly = monthly_best_s2(s2)
    t0, t1 = pick_t0_t1(s2)

    downloaded = []
    for label, feat in (("T0", t0), ("T1", t1)):
        if not feat:
            continue
        thumb = (feat.get("assets") or {}).get("thumbnail", {}).get("href")
        if not thumb:
            continue
        dest = thumbs_dir / f"{label}_{feat['id']}_preview.jpg"
        try:
            _get(thumb, dest)
            downloaded.append(
                {
                    "label": label,
                    "id": feat["id"],
                    "path": str(dest.relative_to(OUT_DIR.parent)),
                    "sha256": sha256_file(dest),
                    "datetime": feat.get("datetime"),
                    "eo:cloud_cover": feat.get("eo:cloud_cover"),
                }
            )
            print(f"Thumbnail {label}: {dest.name}")
        except Exception as exc:  # noqa: BLE001
            print(f"Falha thumbnail {label}: {exc}", file=sys.stderr)

    manifest = {
        "missao": "degradacao_ambiental_entorno",
        "ativo": "REPAR + bases vizinhas",
        "municipio": "Araucária/PR",
        "bbox_envelope_publico": BBOX,
        "periodo": DATETIME_RANGE,
        "iniciado_utc": started,
        "concluido_utc": datetime.now(timezone.utc).isoformat(),
        "fonte_stac": STAC_SEARCH,
        "soberania_nota": (
            "Ingestão de metadados/previews de dados abertos Copernicus via catálogo público. "
            "Em produção operacional de infraestrutura crítica, preferir armazenamento "
            "com soberania brasileira e canal autorizado."
        ),
        "sentinel2_l2a": {
            "count": len(s2),
            "cloud_cover_max": S2_CLOUD_MAX,
            "por_mes": dict(sorted(s2_months.items())),
            "catalog_sha256": s2_hash,
            "t0": t0,
            "t1": t1,
            "melhor_por_mes": best_monthly,
        },
        "sentinel1_grd": {
            "count": len(s1),
            "por_mes": dict(sorted(s1_months.items())),
            "catalog_sha256": s1_hash,
            "papel": "backup nuvem",
        },
        "thumbnails": downloaded,
        "hitl": "Alertas 🟠/🔴 exigem validação humana antes de ação externa.",
        "limitacoes": [
            "Nuvens, ângulo de visada e resolução limitam inferências.",
            "Envelope público não substitui polígono oficial credenciado.",
            "Previews não constituem análise espectral completa (NDVI/NBR).",
        ],
    }
    man_hash = write_json(OUT_DIR / "manifest.json", manifest)

    boletim = {
        "ativo_territorio": "REPAR + bases vizinhas — Araucária/PR",
        "status": "🟡 Atenção — monitoramento (catálogo ingerido; análise espectral pendente)",
        "confianca": "Média (cobertura temporal confirmada; sem NDVI/change detection ainda)",
        "risco": "Indeterminado até processamento T0/T1 — sem indício confirmado nesta etapa",
        "ingestao": {
            "s2_cenas_cloud_lt_40": len(s2),
            "s1_cenas": len(s1),
            "cobertura_mensal_s2": dict(sorted(s2_months.items())),
            "cobertura_mensal_s1": dict(sorted(s1_months.items())),
            "t0_id": t0.get("id") if t0 else None,
            "t0_data": (t0.get("datetime") or "")[:10] if t0 else None,
            "t0_nuvem_pct": t0.get("eo:cloud_cover") if t0 else None,
            "t1_id": t1.get("id") if t1 else None,
            "t1_data": (t1.get("datetime") or "")[:10] if t1 else None,
            "t1_nuvem_pct": t1.get("eo:cloud_cover") if t1 else None,
            "manifest_sha256": man_hash,
        },
        "acao_recomendada": (
            "Processar NDVI/change detection no envelope com par T0/T1; "
            "usar Sentinel-1 nos meses com lacuna óptica; validação humana antes de alerta de campo."
        ),
        "conformidade": {
            "finalidade": "degradação ambiental",
            "lgpd": "sem identificação de pessoas/veículos",
            "hitl": True,
            "encaminhamento_se_infracao": "IBAMA / IAT-PR após validação humana",
        },
    }
    write_json(OUT_DIR / "boletim_ingestao.json", boletim)

    # Boletim markdown operacional
    md = f"""# Boletim de ingestão — REPAR + bases (Araucária/PR)

**ATIVO / TERRITÓRIO:** REPAR + bases vizinhas — envelope público  
**STATUS:** 🟡 Atenção — monitoramento  
**CONFIANÇA:** Média (catálogo OK; análise espectral pendente)  
**RISCO:** Indeterminado nesta etapa (sem detecção de mudança ainda)

## Ingestão

| Sensor | Cenas | Papel |
|--------|------:|-------|
| Sentinel-2 L2A (nuvem < {S2_CLOUD_MAX:.0f}%) | {len(s2)} | Óptica principal |
| Sentinel-1 GRD | {len(s1)} | Backup nuvem / umidade |

### Par temporal sugerido

| | ID | Data | Nuvem % |
|---|----|------|--------:|
| T0 | {t0.get('id') if t0 else '—'} | {(t0.get('datetime') or '')[:10] if t0 else '—'} | {t0.get('eo:cloud_cover') if t0 else '—'} |
| T1 | {t1.get('id') if t1 else '—'} | {(t1.get('datetime') or '')[:10] if t1 else '—'} | {t1.get('eo:cloud_cover') if t1 else '—'} |

### Cobertura mensal Sentinel-2
{json.dumps(dict(sorted(s2_months.items())), ensure_ascii=False)}

### Cobertura mensal Sentinel-1
{json.dumps(dict(sorted(s1_months.items())), ensure_ascii=False)}

## AÇÃO RECOMENDADA
Processar NDVI / detecção de mudança no envelope com T0→T1; preencher lacunas ópticas com S1; **validação humana** antes de qualquer alerta 🟠/🔴.

## Conformidade
- Finalidade legítima: degradação ambiental.
- Sem identificação de pessoas ou comunidades.
- HITL obrigatório para ação externa.
- Suspeita de infração → IBAMA / IAT-PR.

## Limitações técnicas
Nuvens, ângulo, resolução; envelope público ≠ polígono oficial; previews ≠ análise espectral completa.
Manifest SHA-256: `{man_hash}`
"""
    (OUT_DIR / "boletim_ingestao.md").write_text(md, encoding="utf-8")

    print(json.dumps(boletim, ensure_ascii=False, indent=2))
    print(f"\nArtefatos em: {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
