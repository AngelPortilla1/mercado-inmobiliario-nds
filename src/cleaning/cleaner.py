"""
Módulo de limpieza y estandarización de avisos inmobiliarios (Semana 3 y Sección 7).
Implementa las 11 reglas auditables documentadas en docs/metodologia.md y docs/decisiones_star.md:
1. Precios y separación de administración (soportando texto y valores numéricos int/float).
2. Área en m² con filtro de plausibilidad urbana [10, 5000].
3. Marcado (no borrado ciego) de valores atípicos por IQR según (municipio, operacion).
4. Estandarización geográfica (minúsculas, sin tildes, correspondencia DANE DIVIPOLA).
5. Deduplicación intra-fuente (fecha_captura, fuente, id_aviso_fuente).
6. Deduplicación aproximada global blindada contra NaN, conservando el registro más completo.
7. Nulos sin imputación arbitraria.
8. Cálculo de precio_m2 solo con precio y área válidos.
9. Separación estricta de venta y arriendo.
10. Alcance residencial (solo vivienda) aplicado ANTES del cálculo de IQR.
11. Oferta activa con precio publicado (exclusión de vendidos/arrendados y sin precio).

Ejecución CLI reproducible:
    uv run python -m src.cleaning.cleaner --date 2026-11-21
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd

from src.cleaning.parsers.schema import (
    INTERIM_COLUMNS,
    STANDARD_COLUMNS,
    validate_raw_dataframe,
)

logger = logging.getLogger(__name__)

MIN_AREA_M2 = 10.0
MAX_AREA_M2 = 5000.0
SMALL_SAMPLE_THRESHOLD = 15

MAPA_MUNICIPIOS_DANE: Dict[str, str] = {
    "pamplona": "54518",
    "cucuta": "54001",
    "san jose de cucuta": "54001",
    "los patios": "54405",
    "villa del rosario": "54874",
    "el zulia": "54261",
    "san cayetano": "54673",
    "ocana": "54498",
}

# Nombres canónicos alineados con dim_municipio en sql/schema.sql
MUNICIPIO_CANONICO_MAP: Dict[str, str] = {
    "san jose de cucuta": "cucuta",
}

# Regla 10: Taxonomía canónica de vivienda (exclusivamente residencial)
TIPO_INMUEBLE_VIVIENDA_MAP: Dict[str, str] = {
    "apartamento": "apartamento",
    "casa": "casa",
    "apartaestudio": "apartaestudio",
    "duplex": "duplex",
    "casa campestre": "casa_campestre",
    "casa_campestre": "casa_campestre",
    "casa lote": "casa_lote",
    "casa_lote": "casa_lote",
    "casalote": "casa_lote",
    "cabana": "cabana",
}

INT_NULLABLE_COLUMNS = ("habitaciones", "banos", "parqueaderos", "estrato")


def normalize_text(value: Optional[str]) -> Optional[str]:
    """Convierte a minúsculas, elimina tildes y colapsa espacios múltiples."""
    if value is None or pd.isna(value):
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def normalize_tipo_inmueble(value: Optional[str]) -> Optional[str]:
    """Normaliza `tipo_inmueble` y mapea variantes residenciales a su nombre canónico."""
    norm = normalize_text(value)
    if norm is None:
        return None
    return TIPO_INMUEBLE_VIVIENDA_MAP.get(norm, norm)


def is_residential_type(normalized_tipo: Optional[str]) -> bool:
    """Devuelve True si el tipo normalizado pertenece al universo de vivienda (Regla 10)."""
    if normalized_tipo is None:
        return False
    return normalized_tipo in TIPO_INMUEBLE_VIVIENDA_MAP


def parse_price_and_admin(raw_text: Any) -> Tuple[Optional[float], Optional[float]]:
    """
    Regla 1: Convierte valores numéricos (int/float) o cadenas como
    '$ 1.300.000 + $ 150.000 admin' a tupla (precio, administracion) en COP.
    Maneja explícitamente tipos numéricos para no multiplicar floats por 10.
    """
    if raw_text is None or isinstance(raw_text, bool) or pd.isna(raw_text):
        return None, None

    if isinstance(raw_text, (int, float, np.integer, np.floating)):
        val = float(raw_text)
        return (val if val > 0 else None), None

    text = str(raw_text).strip().lower()
    if not text:
        return None, None

    # Buscar si hay segmento explícito de administración
    parts = re.split(r"\+|admin|administraci[oó]n", text, maxsplit=1)

    def _extract_number(segment: str) -> Optional[float]:
        seg = segment.strip()
        if not seg:
            return None
        # Soportar float serializado como cadena (ej. "250000000.0" o "1200000.50")
        if re.match(r"^\d+\.\d{1,2}$", seg):
            val = float(seg)
            return val if val > 0 else None
        digits = re.sub(r"[^\d]", "", seg)
        if not digits:
            return None
        val = float(digits)
        return val if val > 0 else None

    precio = _extract_number(parts[0])
    admin = _extract_number(parts[1]) if len(parts) > 1 else None
    return precio, admin


def parse_area_m2(raw_area: Any) -> Optional[float]:
    """
    Regla 2: Extrae el número de '116 m²' y descarta áreas imposibles (< 10 m² o > 5000 m²).
    """
    if raw_area is None or isinstance(raw_area, bool) or pd.isna(raw_area):
        return None
    if isinstance(raw_area, (int, float, np.integer, np.floating)):
        val = float(raw_area)
    else:
        text = str(raw_area).lower().replace("m²", "").replace("m2", "").replace("mts2", "")
        text = text.strip()
        # Si tiene coma decimal (ej. "45,5"), reemplazar por punto; si tiene punto de miles ("1.200"), quitarlo
        if "," in text and "." in text:
            text = text.replace(".", "").replace(",", ".")
        elif "," in text:
            text = text.replace(",", ".")
        elif re.match(r"^\d{1,3}(\.\d{3})+$", text):
            text = text.replace(".", "")

        match = re.search(r"\d+(?:\.\d+)?", text)
        if not match:
            return None
        val = float(match.group(0))

    if val < MIN_AREA_M2 or val > MAX_AREA_M2:
        return None
    return val


def flag_iqr_outliers(df: pd.DataFrame, col: str = "precio_m2") -> pd.Series:
    """
    Regla 3: Marca (1 = atípico, 0 = normal) usando rango intercuartílico por
    (municipio, operacion). No borra registros automáticamente.
    """
    if df.empty or col not in df.columns:
        return pd.Series(0, index=df.index, dtype=int)

    flags = pd.Series(0, index=df.index, dtype=int)
    valid = df[col].notna()

    for (_, _), group in df[valid].groupby(["municipio", "operacion"]):
        if len(group) < 4:
            continue
        q1 = group[col].quantile(0.25)
        q3 = group[col].quantile(0.75)
        iqr = q3 - q1
        lower = q1 - 1.5 * iqr
        upper = q3 + 1.5 * iqr
        outlier_idx = group[(group[col] < lower) | (group[col] > upper)].index
        flags.loc[outlier_idx] = 1

    return flags


def _count_cross_municipality_corrections(df: pd.DataFrame) -> int:
    if "municipio_consulta" not in df.columns or "municipio" not in df.columns or df.empty:
        return 0
    muni_q = df["municipio_consulta"].apply(
        lambda x: normalize_text(str(x).replace("-", " ")) if pd.notna(x) else None
    )
    muni_r = df["municipio"]
    comparable = muni_q.notna() & muni_r.notna()
    return int((comparable & (muni_q != muni_r)).sum())


def _build_segment_summary(df: pd.DataFrame) -> Dict[str, Dict[str, Any]]:
    if df.empty:
        return {}
    summary: Dict[str, Dict[str, Any]] = {}
    for (municipio, operacion), group in df.groupby(["municipio", "operacion"], sort=True):
        key = f"{municipio}__{operacion}"
        sin_outliers = group[(group["is_outlier_iqr"] == 0) & group["precio_m2"].notna()]
        n_total = int(len(group))
        n_con_pm2 = int(group["precio_m2"].notna().sum())
        n_sin_outliers = int(len(sin_outliers))
        mediana_pm2 = (
            round(float(sin_outliers["precio_m2"].median()), 2)
            if n_sin_outliers > 0
            else None
        )
        summary[key] = {
            "municipio": municipio,
            "operacion": operacion,
            "n_total": n_total,
            "n_con_precio_m2": n_con_pm2,
            "n_outliers_iqr": int(group["is_outlier_iqr"].sum()),
            "mediana_precio_m2_sin_outliers": mediana_pm2,
            "advertencia_muestra_pequena": n_total < SMALL_SAMPLE_THRESHOLD,
        }
    return summary


def clean_listings_dataframe(
    df_raw: pd.DataFrame,
    only_residential: bool = True,
    only_active_with_price: bool = True,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """
    Aplica las 11 reglas auditables de limpieza sobre un DataFrame crudo y devuelve:
    (df_limpio, reporte_calidad).

    `df_limpio` se devuelve con las 19 columnas exactas de `INTERIM_COLUMNS`,
    listo para exportarse a `data/interim/` y cargarse con `src/db/load.py`.
    """
    total_inicial = len(df_raw)
    df = df_raw.copy()

    # Garantizar compatibilidad con DataFrames mínimos en pruebas unitarias
    for col in STANDARD_COLUMNS:
        if col not in df.columns:
            df[col] = None
    validate_raw_dataframe(df)

    if "estado_aviso" not in df.columns:
        df["estado_aviso"] = "activo"

    # Regla 4: Normalización geográfica y de campos categóricos
    for col in ("fuente", "operacion", "tipo_inmueble", "municipio", "barrio", "estado_aviso"):
        if col in df.columns:
            df[col] = df[col].apply(normalize_text)

    # Unificar sinónimos de municipio con dim_municipio (ej. 'san jose de cucuta' -> 'cucuta')
    df["municipio"] = df["municipio"].replace(MUNICIPIO_CANONICO_MAP)
    municipios_corregidos = _count_cross_municipality_corrections(df)

    # Regla 11a: Exclusión de avisos inactivos (Vendido / Arrendado)
    descartados_inactivos = 0
    desglose_inactivos: Dict[str, int] = {}
    if only_active_with_price:
        inactive_mask = df["estado_aviso"].fillna("activo") != "activo"
        descartados_inactivos = int(inactive_mask.sum())
        if descartados_inactivos > 0:
            desglose_inactivos = {
                str(k): int(v)
                for k, v in df.loc[inactive_mask, "fuente"].fillna("desconocida").value_counts().items()
            }
        df = df[~inactive_mask].copy()

    # Regla 1: Precios y administración (soporta int, float y cadenas de texto)
    parsed_prices = df["precio"].apply(parse_price_and_admin)
    df["precio"] = [p[0] for p in parsed_prices]
    admin_extra = [p[1] for p in parsed_prices]
    parsed_admin = df["administracion"].apply(lambda x: parse_price_and_admin(x)[0])
    df["administracion"] = [
        a if a is not None else e for a, e in zip(parsed_admin, admin_extra)
    ]

    # Regla 11b: Exclusión de avisos sin precio publicado (precio NULL o <= 0)
    descartados_sin_precio = 0
    desglose_sin_precio: Dict[str, int] = {}
    if only_active_with_price:
        no_price_mask = df["precio"].isna() | (df["precio"] <= 0)
        descartados_sin_precio = int(no_price_mask.sum())
        if descartados_sin_precio > 0:
            desglose_sin_precio = {
                str(k): int(v)
                for k, v in df.loc[no_price_mask, "fuente"].fillna("desconocida").value_counts().items()
            }
        df = df[~no_price_mask].copy()

    # Regla 9: Validar operación estrictamente en ('venta', 'arriendo')
    invalid_op_mask = ~df["operacion"].isin(["venta", "arriendo"])
    descartados_operacion = int(invalid_op_mask.sum())
    df = df[~invalid_op_mask].copy()

    # Regla 4: Validar municipio contra DANE DIVIPOLA
    df["codigo_dane"] = df["municipio"].map(MAPA_MUNICIPIOS_DANE)
    invalid_muni_mask = df["codigo_dane"].isna()
    descartados_municipio = int(invalid_muni_mask.sum())
    df = df[~invalid_muni_mask].copy()

    # Regla 10: Alcance residencial (solo vivienda) — aplicado ANTES de calcular IQR
    descartados_no_vivienda = 0
    desglose_no_vivienda: Dict[str, int] = {}
    if only_residential:
        non_res_mask = ~df["tipo_inmueble"].apply(is_residential_type)
        descartados_no_vivienda = int(non_res_mask.sum())
        if descartados_no_vivienda > 0:
            desglose_no_vivienda = {
                str(k): int(v)
                for k, v in df.loc[non_res_mask, "tipo_inmueble"].fillna("sin_tipo").value_counts().items()
            }
        df = df[~non_res_mask].copy()
    df["tipo_inmueble"] = df["tipo_inmueble"].apply(normalize_tipo_inmueble)

    # Regla 2: Área en m² con filtro de plausibilidad urbana [10, 5000]
    areas_antes = int(df["area_m2"].notna().sum())
    df["area_m2"] = df["area_m2"].apply(parse_area_m2)
    areas_descartadas = int(areas_antes - df["area_m2"].notna().sum())

    # Normalizar tipos enteros anulables (Regla 7: conservar NaN sin imputar)
    for int_col in INT_NULLABLE_COLUMNS:
        df[int_col] = pd.to_numeric(df[int_col], errors="coerce").astype("Int64")

    # Regla 5: Duplicados dentro de una misma fuente en la misma fecha
    df["_completitud"] = df[list(STANDARD_COLUMNS)].notna().sum(axis=1)
    df = df.sort_values(
        by=["_completitud", "fuente", "id_aviso_fuente"],
        ascending=[False, True, True],
        kind="mergesort",
    )
    antes_dedup_intra = len(df)
    df = df.drop_duplicates(subset=["fecha_captura", "fuente", "id_aviso_fuente"], keep="first").copy()
    duplicados_intra_fuente = int(antes_dedup_intra - len(df))

    # Regla 6 (Opción A): Deduplicación aproximada global blindada contra NaN,
    # conservando el registro con mayor completitud de campos
    df["_precio_round"] = df["precio"].apply(lambda x: round(float(x), -4) if pd.notna(x) else -1.0)
    df["_area_round"] = df["area_m2"].apply(lambda x: round(float(x)) if pd.notna(x) else -1)

    antes_dedup_inter = len(df)
    mask_valid_key = (
        (df["_precio_round"] > 0)
        & (df["_area_round"] > 0)
        & df["barrio"].notna()
        & df["habitaciones"].notna()
    )
    dedup_subset = [
        "fecha_captura",
        "municipio",
        "operacion",
        "barrio",
        "_area_round",
        "_precio_round",
        "habitaciones",
    ]
    df_valid_key = df[mask_valid_key].drop_duplicates(subset=dedup_subset, keep="first")
    df = pd.concat([df_valid_key, df[~mask_valid_key]], ignore_index=True)
    duplicados_inter_fuente = int(antes_dedup_inter - len(df))
    df = df.drop(columns=["_completitud", "_precio_round", "_area_round"])

    # Regla 8: Precio por m² solo cuando precio y área son válidos
    df["precio_m2"] = np.where(
        df["precio"].notna() & df["area_m2"].notna() & (df["area_m2"] > 0),
        (df["precio"] / df["area_m2"]).round(2),
        np.nan,
    )

    # Regla 3: Marcar outliers por IQR según (municipio, operacion) — sin borrar
    df["is_outlier_iqr"] = flag_iqr_outliers(df, col="precio_m2")

    # Orden determinístico y proyección exacta a INTERIM_COLUMNS (compatible con load.py)
    df = df.reindex(columns=list(INTERIM_COLUMNS))
    df = df.sort_values(
        by=["fecha_captura", "municipio", "operacion", "fuente", "id_aviso_fuente"],
        kind="mergesort",
    ).reset_index(drop=True)

    # Reporte de calidad auditable (Semana 3)
    pct_vacios = (df.isna().mean() * 100).round(2).to_dict() if not df.empty else {col: 0.0 for col in INTERIM_COLUMNS}
    reporte_calidad: Dict[str, Any] = {
        "total_registros_entrada": total_inicial,
        "total_registros_limpios": int(len(df)),
        "municipios_corregidos_validacion_cruzada": municipios_corregidos,
        "descartados_inactivos": descartados_inactivos,
        "desglose_descartados_inactivos": desglose_inactivos,
        "descartados_sin_precio": descartados_sin_precio,
        "desglose_descartados_sin_precio": desglose_sin_precio,
        "descartados_operacion_invalida": descartados_operacion,
        "descartados_municipio_fuera_alcance": descartados_municipio,
        "descartados_no_vivienda": descartados_no_vivienda,
        "desglose_descartados_no_vivienda": desglose_no_vivienda,
        "areas_fuera_de_rango_10_5000_m2": areas_descartadas,
        "duplicados_intra_fuente_eliminados": duplicados_intra_fuente,
        "duplicados_inter_fuente_eliminados": duplicados_inter_fuente,
        "outliers_iqr_marcados": int(df["is_outlier_iqr"].sum()) if not df.empty else 0,
        "porcentaje_nulos_por_campo": pct_vacios,
        "resumen_por_municipio_operacion": _build_segment_summary(df),
    }
    return df, reporte_calidad


def run_cleaning_for_date(
    capture_date: Optional[str] = None,
    raw_base_dir: Path = Path("data/raw"),
    interim_dir: Path = Path("data/interim"),
    reports_dir: Path = Path("reports"),
) -> Dict[str, Any]:
    """
    Ejecuta el flujo completo de Semana 3 para una fecha de captura:
    1. Parsea las 5 fuentes crudas desde `data/raw/<fuente>/<fecha>/`.
    2. Guarda el consolidado crudo parseado en `data/interim/avisos_crudos_parseados_<fecha>.parquet`.
    3. Aplica las 11 reglas en `clean_listings_dataframe()`.
    4. Exporta `data/interim/avisos_limpios_<fecha>.parquet` y `.csv`.
    5. Guarda el reporte de calidad en `reports/calidad_<fecha>.json`.
    """
    from src.cleaning.parsers import list_available_capture_dates, parse_all_raw

    target_date = capture_date
    if target_date is None:
        available = list_available_capture_dates(raw_base_dir)
        if not available:
            raise FileNotFoundError(f"No se encontraron fechas de captura en {raw_base_dir}")
        target_date = available[-1]

    df_parsed = parse_all_raw(capture_date=target_date, raw_base_dir=raw_base_dir)
    df_clean, reporte = clean_listings_dataframe(df_parsed)

    interim_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    raw_parquet_path = interim_dir / f"avisos_crudos_parseados_{target_date}.parquet"
    clean_parquet_path = interim_dir / f"avisos_limpios_{target_date}.parquet"
    clean_csv_path = interim_dir / f"avisos_limpios_{target_date}.csv"
    report_json_path = reports_dir / f"calidad_{target_date}.json"

    df_parsed.to_parquet(raw_parquet_path, index=False)
    df_clean.to_parquet(clean_parquet_path, index=False)
    df_clean.to_csv(clean_csv_path, index=False, encoding="utf-8")

    payload_report = {
        "fecha_captura": target_date,
        "archivos_generados": {
            "crudos_parseados_parquet": str(raw_parquet_path),
            "limpios_parquet": str(clean_parquet_path),
            "limpios_csv": str(clean_csv_path),
        },
        **reporte,
    }
    report_json_path.write_text(
        json.dumps(payload_report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    logger.info(
        "[Cleaning] %s -> %d entrada | %d limpios | reporte en %s",
        target_date,
        reporte["total_registros_entrada"],
        reporte["total_registros_limpios"],
        report_json_path,
    )
    return payload_report


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="Parsea los archivos crudos, aplica las 11 reglas de limpieza y exporta a data/interim/."
    )
    parser.add_argument(
        "--date",
        dest="capture_date",
        default=None,
        help="Fecha de captura YYYY-MM-DD (por defecto toma la más reciente en data/raw/).",
    )
    args = parser.parse_args()
    summary = run_cleaning_for_date(capture_date=args.capture_date)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
