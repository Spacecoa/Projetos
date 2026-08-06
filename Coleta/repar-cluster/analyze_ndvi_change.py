#!/usr/bin/env python3
"""
NDVI + change detection T0→T1 no envelope REPAR + bases (Araucária/PR).
Sentinel-1 como suporte nos meses com lacuna óptica.
Alertas 🟠/🔴 exigem validação humana (HITL) antes de ação externa.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import requests
import rasterio
from rasterio.enums import Resampling
from rasterio.windows import from_bounds
from rasterio.warp import transform_bounds

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = DATA / "analise"
BBOX = [-49.410, -25.618, -49.307, -25.522]  # W S E N — envelope público
T0_ID = "S2A_22JFS_20250813_0_L2A"
T1_ID = "S2A_22JFS_20260719_0_L2A"
STAC_SEARCH = "https://earth-search.aws.element84.com/v1/search"
USER_AGENT = "repar-cluster-ndvi/1.0 (environmental monitoring; HITL)"

# SCL (Sentinel-2 L2A): manter vegetação/solo/água; excluir nuvem/sombra/neve/nodata
SCL_VALID = {2, 4, 5, 6, 7}  # dark, vegetation, not_vegetated, water, unclassified

# Limiares de mudança (ΔNDVI = T1 - T0); valores negativos = perda de vegetação
LOSS_MODERATE = -0.15
LOSS_SEVERE = -0.25
GAIN = 0.15

# Lacuna óptica: mês com < 2 cenas S2 (nuvem < 40%) no catálogo ingerido
OPTICAL_GAP_MAX_SCENES = 1


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, obj: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return sha256_file(path)


def fetch_item(scene_id: str) -> dict:
    r = requests.post(
        STAC_SEARCH,
        json={"collections": ["sentinel-2-l2a"], "ids": [scene_id], "limit": 1},
        timeout=90,
        headers={"User-Agent": USER_AGENT},
    )
    r.raise_for_status()
    feats = r.json().get("features", [])
    if not feats:
        raise RuntimeError(f"Cena não encontrada no STAC: {scene_id}")
    return feats[0]


def read_window(
    href: str,
    bbox: list[float],
    reference_profile: dict | None = None,
    resampling: Resampling = Resampling.bilinear,
):
    """Lê janela do COG no bbox (EPSG:4326). Reamostra para grade de referência se fornecida."""
    with rasterio.Env(AWS_NO_SIGN_REQUEST="YES", GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
        with rasterio.open(href) as ds:
            left, bottom, right, top = transform_bounds("EPSG:4326", ds.crs, *bbox, densify_pts=21)
            if reference_profile is None:
                window = from_bounds(left, bottom, right, top, transform=ds.transform)
                data = ds.read(1, window=window, boundless=True, fill_value=0).astype("float32")
                transform = ds.window_transform(window)
                profile = {
                    "crs": ds.crs,
                    "transform": transform,
                    "height": data.shape[0],
                    "width": data.shape[1],
                    "dtype": "float32",
                }
                return data, profile
            dest = np.zeros(
                (reference_profile["height"], reference_profile["width"]), dtype="float32"
            )
            rasterio.warp.reproject(
                source=rasterio.band(ds, 1),
                destination=dest,
                src_transform=ds.transform,
                src_crs=ds.crs,
                dst_transform=reference_profile["transform"],
                dst_crs=reference_profile["crs"],
                resampling=resampling,
            )
            return dest, reference_profile


def ndvi(red: np.ndarray, nir: np.ndarray) -> np.ndarray:
    # Reflectância Sentinel-2 L2A tipicamente escala 0–10000
    red_f = red.astype("float32")
    nir_f = nir.astype("float32")
    denom = nir_f + red_f
    out = np.full(red_f.shape, np.nan, dtype="float32")
    valid = denom != 0
    out[valid] = (nir_f[valid] - red_f[valid]) / denom[valid]
    out[(red_f == 0) & (nir_f == 0)] = np.nan
    return out


def severity_from_metrics(metrics: dict) -> tuple[str, str, bool, str]:
    """Retorna (status, confiança, hitl_obrigatorio, nota_interpretativa)."""
    loss_ha = metrics["perda_moderada_ha"] + metrics["perda_severa_ha"]
    severe_ha = metrics["perda_severa_ha"]
    mean_d = metrics["delta_ndvi_medio"]
    valid_ha = max(metrics["area_valida_ha"], 1e-6)
    frac_loss = loss_ha / valid_ha
    frac_severe = severe_ha / valid_ha

    nota = (
        "Perdas localizadas em mosaico urbano-industrial-agrícola podem refletir colheita, "
        "manejo ou obras — não equivalem automaticamente a dano ambiental da instalação. "
        "Exige-se interpretação humana dos hotspots."
    )

    # Saldo líquido positivo: prioriza fração de hotspots, não hectares brutos
    if mean_d is not None and mean_d >= 0:
        if frac_severe >= 0.05 or severe_ha >= 200:
            return (
                "🟠 Alerta — verificação de campo (validação humana obrigatória)",
                "Média",
                True,
                nota + " Saldo NDVI do envelope é não-negativo; focar hotspots severos.",
            )
        if frac_loss >= 0.03 or severe_ha >= 50 or loss_ha >= 100:
            return (
                "🟡 Atenção — monitoramento",
                "Média",
                False,
                nota + " Saldo NDVI do envelope positivo; monitorar clusters de perda.",
            )
        return "🟢 Normal", "Média", False, nota

    # Saldo líquido negativo
    if frac_severe >= 0.05 or severe_ha >= 50 or mean_d <= -0.12:
        return (
            "🔴 Crítico — intervenção imediata (após validação humana)",
            "Média",
            True,
            nota,
        )
    if frac_loss >= 0.03 or severe_ha >= 15 or mean_d <= -0.08:
        return (
            "🟠 Alerta — verificação de campo (validação humana obrigatória)",
            "Média",
            True,
            nota,
        )
    if loss_ha >= 5 or mean_d <= -0.04:
        return "🟡 Atenção — monitoramento", "Média", False, nota
    return "🟢 Normal", "Média", False, nota


def load_optical_gaps() -> list[dict]:
    cat_s2 = json.loads((DATA / "catalog" / "sentinel2_l2a.json").read_text(encoding="utf-8"))
    cat_s1 = json.loads((DATA / "catalog" / "sentinel1_grd.json").read_text(encoding="utf-8"))
    s2_by_month: dict[str, list] = {}
    for f in cat_s2["features"]:
        m = (f.get("datetime") or "")[:7]
        s2_by_month.setdefault(m, []).append(f)
    s1_by_month: dict[str, list] = {}
    for f in cat_s1["features"]:
        m = (f.get("datetime") or "")[:7]
        s1_by_month.setdefault(m, []).append(f)

    gaps = []
    for month in sorted(s2_by_month):
        n = len(s2_by_month[month])
        if n <= OPTICAL_GAP_MAX_SCENES:
            s1_ids = [x["id"] for x in s1_by_month.get(month, [])][:5]
            gaps.append(
                {
                    "mes": month,
                    "cenas_s2": n,
                    "motivo": f"≤{OPTICAL_GAP_MAX_SCENES} cena(s) óptica(s) com nuvem < 40%",
                    "cenas_s1_disponiveis": len(s1_by_month.get(month, [])),
                    "s1_amostra_ids": s1_ids,
                    "acao": "Usar Sentinel-1 (backscatter VV/VH) como backup neste mês",
                }
            )
    return gaps


def save_geotiff(path: Path, array: np.ndarray, profile: dict, nodata: float = -9999.0) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.where(np.isfinite(array), array, nodata).astype("float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=arr.shape[0],
        width=arr.shape[1],
        count=1,
        dtype="float32",
        crs=profile["crs"],
        transform=profile["transform"],
        nodata=nodata,
        compress="deflate",
    ) as dst:
        dst.write(arr, 1)
    return sha256_file(path)


def save_png_preview(path: Path, delta: np.ndarray, mask: np.ndarray) -> str:
    """PNG simples: perda=vermelho, ganho=verde, estável=cinza."""
    try:
        from PIL import Image
    except ImportError:
        # fallback sem pillow: pula preview
        return ""

    rgb = np.zeros((delta.shape[0], delta.shape[1], 3), dtype=np.uint8)
    valid = mask & np.isfinite(delta)
    rgb[~valid] = (20, 20, 20)
    stable = valid & (delta > LOSS_MODERATE) & (delta < GAIN)
    mod = valid & (delta <= LOSS_MODERATE) & (delta > LOSS_SEVERE)
    sev = valid & (delta <= LOSS_SEVERE)
    gain = valid & (delta >= GAIN)
    rgb[stable] = (160, 160, 160)
    rgb[mod] = (220, 140, 40)
    rgb[sev] = (200, 40, 40)
    rgb[gain] = (40, 160, 80)
    Image.fromarray(rgb, mode="RGB").save(path, optimize=True)
    return sha256_file(path)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    print("=== NDVI + change detection T0→T1 ===")
    print(f"BBOX {BBOX}")
    print(f"T0 {T0_ID} | T1 {T1_ID}")

    t0_item = fetch_item(T0_ID)
    t1_item = fetch_item(T1_ID)

    def assets(item: dict) -> dict[str, str]:
        a = item["assets"]
        return {"red": a["red"]["href"], "nir": a["nir"]["href"], "scl": a["scl"]["href"]}

    a0, a1 = assets(t0_item), assets(t1_item)

    print("Lendo COGs (janela envelope)...")
    red0, profile = read_window(a0["red"], BBOX)
    nir0, _ = read_window(a0["nir"], BBOX, profile, Resampling.bilinear)
    scl0, _ = read_window(a0["scl"], BBOX, profile, Resampling.nearest)
    red1, _ = read_window(a1["red"], BBOX, profile, Resampling.bilinear)
    nir1, _ = read_window(a1["nir"], BBOX, profile, Resampling.bilinear)
    scl1, _ = read_window(a1["scl"], BBOX, profile, Resampling.nearest)

    scl0_i = np.rint(scl0).astype("uint8")
    scl1_i = np.rint(scl1).astype("uint8")
    mask0 = np.isin(scl0_i, list(SCL_VALID))
    mask1 = np.isin(scl1_i, list(SCL_VALID))
    mask = mask0 & mask1

    ndvi0 = ndvi(red0, nir0)
    ndvi1 = ndvi(red1, nir1)
    delta = ndvi1 - ndvi0
    delta[~mask] = np.nan

    pixel_ha = 0.01  # 10 m × 10 m
    valid_n = int(np.sum(mask & np.isfinite(delta)))
    valid_ha = valid_n * pixel_ha

    loss_mod = mask & np.isfinite(delta) & (delta <= LOSS_MODERATE) & (delta > LOSS_SEVERE)
    loss_sev = mask & np.isfinite(delta) & (delta <= LOSS_SEVERE)
    gain_m = mask & np.isfinite(delta) & (delta >= GAIN)

    metrics = {
        "pixels_validos": valid_n,
        "area_valida_ha": round(valid_ha, 2),
        "ndvi_t0_medio": float(np.nanmean(ndvi0[mask])) if valid_n else None,
        "ndvi_t1_medio": float(np.nanmean(ndvi1[mask])) if valid_n else None,
        "delta_ndvi_medio": float(np.nanmean(delta[mask])) if valid_n else None,
        "delta_ndvi_p10": float(np.nanpercentile(delta[mask], 10)) if valid_n else None,
        "delta_ndvi_p90": float(np.nanpercentile(delta[mask], 90)) if valid_n else None,
        "perda_moderada_ha": round(float(np.sum(loss_mod)) * pixel_ha, 2),
        "perda_severa_ha": round(float(np.sum(loss_sev)) * pixel_ha, 2),
        "ganho_vegetacao_ha": round(float(np.sum(gain_m)) * pixel_ha, 2),
        "limiares": {
            "perda_moderada_delta_ndvi": LOSS_MODERATE,
            "perda_severa_delta_ndvi": LOSS_SEVERE,
            "ganho_delta_ndvi": GAIN,
        },
    }

    status, confianca, hitl, nota_interp = severity_from_metrics(metrics)
    gaps = load_optical_gaps()

    # Artefatos raster
    h0 = save_geotiff(OUT / "ndvi_t0.tif", np.where(mask0, ndvi0, np.nan), profile)
    h1 = save_geotiff(OUT / "ndvi_t1.tif", np.where(mask1, ndvi1, np.nan), profile)
    hd = save_geotiff(OUT / "delta_ndvi.tif", delta, profile)
    png_hash = ""
    try:
        png_hash = save_png_preview(OUT / "delta_ndvi_preview.png", delta, mask)
    except Exception as exc:  # noqa: BLE001
        print(f"Preview PNG: {exc}", file=sys.stderr)

    # Classes de mudança (1=estável, 2=perda mod, 3=perda sev, 4=ganho, 0=nodata)
    classes = np.zeros(delta.shape, dtype="uint8")
    classes[mask & np.isfinite(delta)] = 1
    classes[loss_mod] = 2
    classes[loss_sev] = 3
    classes[gain_m] = 4
    with rasterio.open(
        OUT / "change_classes.tif",
        "w",
        driver="GTiff",
        height=classes.shape[0],
        width=classes.shape[1],
        count=1,
        dtype="uint8",
        crs=profile["crs"],
        transform=profile["transform"],
        nodata=0,
        compress="deflate",
    ) as dst:
        dst.write(classes, 1)
        dst.update_tags(
            legend="0=nodata,1=estavel,2=perda_moderada,3=perda_severa,4=ganho"
        )
    hc = sha256_file(OUT / "change_classes.tif")

    resultado = {
        "ativo_territorio": "REPAR + bases vizinhas — Araucária/PR",
        "metodo": {
            "indices": "NDVI = (NIR-Red)/(NIR+Red) em Sentinel-2 L2A",
            "change_detection": "ΔNDVI = NDVI_T1 - NDVI_T0 com máscara SCL válida em ambos",
            "s1_backup": "Meses com ≤1 cena S2 (nuvem < 40%) → priorizar Sentinel-1 GRD",
            "incerteza": [
                "Variação fenológica residual (ambos em inverno austral — risco reduzido)",
                "Máscara SCL pode omitir nuvens finas",
                "Envelope público ≠ polígono oficial; 10 m de resolução",
            ],
        },
        "par_temporal": {
            "t0": {
                "id": T0_ID,
                "data": "13/08/2025",
                "nuvem_cena_pct": t0_item["properties"].get("eo:cloud_cover"),
            },
            "t1": {
                "id": T1_ID,
                "data": "19/07/2026",
                "nuvem_cena_pct": t1_item["properties"].get("eo:cloud_cover"),
            },
            "tempo_decorrido_meses": 11,
        },
        "bbox_envelope_publico": BBOX,
        "metricas": metrics,
        "status": status,
        "confianca": confianca,
        "hitl_obrigatorio": hitl,
        "nota_interpretativa": nota_interp,
        "lacunas_opticas_s1": gaps,
        "artefatos": {
            "ndvi_t0_tif_sha256": h0,
            "ndvi_t1_tif_sha256": h1,
            "delta_ndvi_tif_sha256": hd,
            "change_classes_tif_sha256": hc,
            "delta_preview_png_sha256": png_hash or None,
        },
        "iniciado_utc": started,
        "concluido_utc": datetime.now(timezone.utc).isoformat(),
        "conformidade": {
            "finalidade": "degradação ambiental",
            "lgpd": "sem identificação de pessoas/veículos",
            "acao_coercitiva": "proibida sem revisão humana e contextualização jurídica",
            "encaminhamento_se_infracao": "IBAMA / IAT-PR após validação humana",
        },
    }

    loss_total = metrics["perda_moderada_ha"] + metrics["perda_severa_ha"]
    if hitl:
        acao = (
            "VALIDAÇÃO HUMANA OBRIGATÓRIA antes de qualquer ação externa. "
            f"Revisar hotspots de perda (~{loss_total:.1f} ha; severa "
            f"{metrics['perda_severa_ha']:.1f} ha) no delta_ndvi; "
            "descartar colheita/obras licenciadas; se confirmar anomalia sem lastro, "
            "encaminhar a IAT-PR/IBAMA. Usar S1 nos meses de lacuna óptica listados."
        )
    else:
        acao = (
            "Manter monitoramento e revisão humana dos hotspots no delta_ndvi "
            f"(~{loss_total:.1f} ha de perda espectral; severa "
            f"{metrics['perda_severa_ha']:.1f} ha). "
            "Confrontar com ciclo agrícola e obras. Usar Sentinel-1 nos meses de lacuna óptica. "
            "Nenhuma ação coercitiva indicada sem validação humana."
        )
    resultado["acao_recomendada"] = acao
    resultado["risco"] = (
        f"Perda vegetação (ΔNDVI≤{LOSS_MODERATE}): {loss_total:.2f} ha "
        f"(severa ≤{LOSS_SEVERE}: {metrics['perda_severa_ha']:.2f} ha); "
        f"ΔNDVI médio={metrics['delta_ndvi_medio']:.4f}"
        if metrics["delta_ndvi_medio"] is not None
        else "Indeterminado"
    )

    write_json(OUT / "resultado_ndvi_change.json", resultado)

    # Tabela comparação temporal
    md = f"""# Boletim analítico — NDVI + change detection

**ATIVO / TERRITÓRIO:** REPAR + bases vizinhas — Araucária/PR  
**STATUS:** {status}  
**CONFIANÇA:** {confianca}  
**HITL:** {"SIM — validação humana obrigatória antes de ação externa" if hitl else "Supervisão rotineira; validar hotspots antes de escalar"}

## RISCO
{resultado["risco"]}

**Nota:** {nota_interp}

## Comparação temporal

| | Estado anterior (T0) | Estado atual (T1) | Magnitude | Tempo |
|---|---------------------|-------------------|-----------|-------|
| NDVI médio (máscara válida) | {metrics["ndvi_t0_medio"]:.4f} | {metrics["ndvi_t1_medio"]:.4f} | Δ={metrics["delta_ndvi_medio"]:.4f} | ~11 meses |
| Perda moderada (ha) | — | — | {metrics["perda_moderada_ha"]:.2f} ha | 13/08/2025 → 19/07/2026 |
| Perda severa (ha) | — | — | {metrics["perda_severa_ha"]:.2f} ha | idem |
| Ganho vegetação (ha) | — | — | {metrics["ganho_vegetacao_ha"]:.2f} ha | idem |
| Área válida analisada | — | — | {metrics["area_valida_ha"]:.2f} ha | — |

Par: `{T0_ID}` → `{T1_ID}`

## Lacunas ópticas → Sentinel-1

| Mês | Cenas S2 | Cenas S1 | Ação |
|-----|--------:|--------:|------|
"""
    for g in gaps:
        md += f"| {g['mes']} | {g['cenas_s2']} | {g['cenas_s1_disponiveis']} | {g['acao']} |\n"
    if not gaps:
        md += "| — | — | — | Nenhuma lacuna crítica (todos os meses com ≥2 cenas S2) |\n"

    md += f"""

## Método (explicabilidade)
- Sensor: Sentinel-2 L2A (bandas Red/NIR) + máscara SCL.
- Algoritmo: NDVI e ΔNDVI pixel a pixel (10 m); classes por limiares {LOSS_MODERATE}/{LOSS_SEVERE}/{GAIN}.
- Backup: Sentinel-1 GRD nos meses com ≤1 cena óptica útil.
- Margem de incerteza: nuvens residuais, fenologia, resolução, envelope público.

## AÇÃO RECOMENDADA
{acao}

## Conformidade
- Sem identificação de pessoas/comunidades.
- Sem decisão automatizada com efeito jurídico.
- Suspeita de infração ambiental → IBAMA / IAT-PR **após** validação humana.

## Disclaimer técnico
Previews RGB ≠ análise espectral. Esta etapa usou bandas Red/NIR (NDVI).  
Nuvens, ângulo de visada e resolução limitam conclusões; resultados são **indícios** (“observa-se padrão compatível com”), não prova absoluta.
"""
    (OUT / "boletim_analitico.md").write_text(md, encoding="utf-8")

    # Atualiza boletim operacional raiz
    boletim = {
        "ativo_territorio": resultado["ativo_territorio"],
        "status": status,
        "confianca": confianca,
        "risco": resultado["risco"],
        "hitl_obrigatorio": hitl,
        "nota_interpretativa": nota_interp,
        "metricas_resumo": {
            "delta_ndvi_medio": metrics["delta_ndvi_medio"],
            "perda_total_ha": round(loss_total, 2),
            "perda_severa_ha": metrics["perda_severa_ha"],
            "area_valida_ha": metrics["area_valida_ha"],
        },
        "par_temporal": resultado["par_temporal"],
        "lacunas_opticas_s1": gaps,
        "acao_recomendada": acao,
        "artefatos_dir": "Coleta/repar-cluster/data/analise/",
        "conformidade": resultado["conformidade"],
        "disclaimer": (
            "Previews RGB ≠ análise espectral. NDVI/ΔNDVI sujeitos a nuvem residual, "
            "ângulo e resolução. Indícios exigem validação humana para 🟠/🔴."
        ),
    }
    write_json(DATA / "boletim_analitico.json", boletim)
    (DATA / "boletim_analitico.md").write_text(md, encoding="utf-8")

    print(json.dumps(boletim, ensure_ascii=False, indent=2))
    print(f"\nArtefatos: {OUT}")
    return 0


if __name__ == "__main__":
    # rasterio.warp usado em read_window
    import rasterio.warp  # noqa: F401,E402

    raise SystemExit(main())
