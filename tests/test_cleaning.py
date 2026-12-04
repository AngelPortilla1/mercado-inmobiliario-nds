"""Pruebas unitarias para verificar las 11 reglas de limpieza y exportación (Semana 3)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from src.cleaning.cleaner import (
    clean_listings_dataframe,
    flag_iqr_outliers,
    is_residential_type,
    normalize_text,
    normalize_tipo_inmueble,
    parse_area_m2,
    parse_price_and_admin,
    run_cleaning_for_date,
)
from src.cleaning.parsers.schema import INTERIM_COLUMNS


def _make_row(**overrides):
    """Genera un aviso residencial activo válido base para pruebas parametrizables."""
    base = {
        "id_aviso_fuente": "A1",
        "fuente": "fincaraiz",
        "url": "https://www.fincaraiz.com.co/venta/pamplona/a1",
        "operacion": "venta",
        "tipo_inmueble": "Apartamento",
        "municipio": "Pamplona",
        "barrio": "Centro",
        "precio": 240_000_000.0,
        "administracion": None,
        "area_m2": 80.0,
        "habitaciones": 3,
        "banos": 2,
        "parqueaderos": 1,
        "estrato": 3,
        "antiguedad": "1 a 8 años",
        "fecha_captura": "2026-11-21",
        "estado_aviso": "activo",
        "municipio_consulta": "pamplona",
    }
    base.update(overrides)
    return base


def test_parse_price_and_admin_strings_and_numeric_regression():
    # Cadenas con y sin administración
    precio, admin = parse_price_and_admin("$ 1.300.000 + $ 120.000 admin")
    assert precio == 1_300_000.0
    assert admin == 120_000.0

    precio_solo, admin_nulo = parse_price_and_admin("$ 250.000.000")
    assert precio_solo == 250_000_000.0
    assert admin_nulo is None

    # Regresión crítica: float / int / float serializado NO deben multiplicarse por 10
    assert parse_price_and_admin(250_000_000.0) == (250_000_000.0, None)
    assert parse_price_and_admin(800_000) == (800_000.0, None)
    assert parse_price_and_admin("250000000.0") == (250_000_000.0, None)
    assert parse_price_and_admin("1200000.50") == (1_200_000.5, None)

    # Valores no válidos o nulos
    assert parse_price_and_admin(0) == (None, None)
    assert parse_price_and_admin(-5000) == (None, None)
    assert parse_price_and_admin(True) == (None, None)
    assert parse_price_and_admin(None) == (None, None)
    assert parse_price_and_admin("Consultar valor") == (None, None)


def test_parse_area_m2_bounds_and_formats():
    assert parse_area_m2("116 m²") == 116.0
    assert parse_area_m2("45,5 m2") == 45.5
    assert parse_area_m2("1.200 m²") == 1200.0
    assert parse_area_m2(10.0) == 10.0
    assert parse_area_m2(5000.0) == 5000.0

    # Regla 2: Descartar áreas fuera de [10, 5000]
    assert parse_area_m2("5 m²") is None
    assert parse_area_m2(9.9) is None
    assert parse_area_m2(5000.1) is None
    assert parse_area_m2("8500 m²") is None
    assert parse_area_m2(False) is None


def test_normalize_text_and_tipo_inmueble():
    assert normalize_text("  San José de Cúcuta ") == "san jose de cucuta"
    assert normalize_text("Pamplona") == "pamplona"
    assert normalize_text("   ") is None

    assert normalize_tipo_inmueble("CASALOTE") == "casa_lote"
    assert normalize_tipo_inmueble("Casa Campestre") == "casa_campestre"
    assert normalize_tipo_inmueble("Cabaña") == "cabana"
    assert is_residential_type("apartamento") is True
    assert is_residential_type("casa_lote") is True
    assert is_residential_type("local") is False
    assert is_residential_type("consultorio") is False
    assert is_residential_type("lote") is False


def test_clean_listings_dataframe_dedup_and_rules():
    raw = pd.DataFrame(
        [
            {
                "id_aviso_fuente": "A1",
                "fuente": "PortalX",
                "url": "https://portalx.com/pamplona/a1",
                "operacion": "Arriendo",
                "tipo_inmueble": "Apartamento",
                "municipio": "Pamplona",
                "barrio": "Centro",
                "precio": "$ 800.000 + $ 50.000 admin",
                "administracion": None,
                "area_m2": "80 m²",
                "habitaciones": 3,
                "banos": 2,
                "fecha_captura": "2026-11-20",
            },
            # Duplicado intra-fuente (mismo id_aviso_fuente, fuente y fecha)
            {
                "id_aviso_fuente": "A1",
                "fuente": "PortalX",
                "url": "https://portalx.com/pamplona/a1",
                "operacion": "Arriendo",
                "tipo_inmueble": "Apartamento",
                "municipio": "Pamplona",
                "barrio": "Centro",
                "precio": "$ 800.000",
                "administracion": None,
                "area_m2": "80 m²",
                "habitaciones": 3,
                "banos": 2,
                "fecha_captura": "2026-11-20",
            },
        ]
    )
    df_clean, report = clean_listings_dataframe(raw)
    assert len(df_clean) == 1
    assert list(df_clean.columns) == list(INTERIM_COLUMNS)
    assert report["duplicados_intra_fuente_eliminados"] == 1
    row = df_clean.iloc[0]
    assert row["codigo_dane"] == "54518"
    assert row["precio"] == 800_000.0
    assert row["administracion"] == 50_000.0
    assert row["precio_m2"] == 10_000.0


def test_rule_4_and_9_dane_synonyms_cross_validation_and_invalid_operation():
    raw = pd.DataFrame(
        [
            # Sinónimo DANE + corrección cruzada (consultado en los-patios pero real es Cúcuta)
            _make_row(
                id_aviso_fuente="1",
                municipio="San José de Cúcuta",
                municipio_consulta="los-patios",
            ),
            # Municipio fuera de Norte de Santander -> descartado
            _make_row(id_aviso_fuente="2", municipio="Bogotá", municipio_consulta="bogota"),
            # Operación inválida -> descartada (Regla 9)
            _make_row(id_aviso_fuente="3", operacion="permuta"),
        ]
    )
    df_clean, report = clean_listings_dataframe(raw)
    assert len(df_clean) == 1
    assert df_clean.loc[0, "municipio"] == "cucuta"
    assert df_clean.loc[0, "codigo_dane"] == "54001"
    assert report["municipios_corregidos_validacion_cruzada"] == 1
    assert report["descartados_municipio_fuera_alcance"] == 1
    assert report["descartados_operacion_invalida"] == 1


def test_rule_11_excludes_inactive_and_missing_price_with_source_breakdown():
    raw = pd.DataFrame(
        [
            _make_row(id_aviso_fuente="1", fuente="bermudez", estado_aviso="activo", precio=200_000_000.0),
            _make_row(id_aviso_fuente="2", fuente="casaclick", estado_aviso="inactivo", precio=240_000_000.0),
            _make_row(id_aviso_fuente="3", fuente="inmobiliariapamplona", estado_aviso="inactivo", precio=None),
            _make_row(id_aviso_fuente="4", fuente="inmobiliariapamplona", estado_aviso="activo", precio=None),
            _make_row(id_aviso_fuente="5", fuente="inmobiliariapamplona", estado_aviso="activo", precio=0),
        ]
    )
    df_clean, report = clean_listings_dataframe(raw)
    assert len(df_clean) == 1
    assert df_clean.loc[0, "id_aviso_fuente"] == "1"
    assert report["descartados_inactivos"] == 2
    assert report["desglose_descartados_inactivos"] == {"casaclick": 1, "inmobiliariapamplona": 1}
    assert report["descartados_sin_precio"] == 2
    assert report["desglose_descartados_sin_precio"] == {"inmobiliariapamplona": 2}


def test_rule_10_residential_filter_runs_before_iqr_and_reports_breakdown():
    # 5 viviendas normales (~3M/m2) + 1 vivienda con error de digitación (30M/m2) + locales/lotes/consultorio
    rows = [
        _make_row(id_aviso_fuente="v1", precio=280_000_000.0, area_m2=100.0, barrio="Centro"),
        _make_row(id_aviso_fuente="v2", precio=300_000_000.0, area_m2=100.0, barrio="Chapinero"),
        _make_row(id_aviso_fuente="v3", precio=310_000_000.0, area_m2=100.0, barrio="El Carmen"),
        _make_row(id_aviso_fuente="v4", precio=320_000_000.0, area_m2=100.0, barrio="La Feria"),
        _make_row(id_aviso_fuente="v5", tipo_inmueble="CASALOTE", precio=330_000_000.0, area_m2=100.0, barrio="Galan"),
        # Outlier real de vivienda (10x)
        _make_row(id_aviso_fuente="v_out", precio=3_000_000_000.0, area_m2=100.0, barrio="Almeyda"),
        # No residenciales que NO deben entrar ni alterar el IQR de vivienda
        _make_row(id_aviso_fuente="nr1", tipo_inmueble="Local", precio=1_800_000_000.0, area_m2=30.0),
        _make_row(id_aviso_fuente="nr2", tipo_inmueble="Consultorio", precio=600_000_000.0, area_m2=25.0),
        _make_row(id_aviso_fuente="nr3", tipo_inmueble="Lote", precio=500_000_000.0, area_m2=1200.0),
        _make_row(id_aviso_fuente="nr4", tipo_inmueble="Bodega", precio=900_000_000.0, area_m2=400.0),
    ]
    df_clean, report = clean_listings_dataframe(pd.DataFrame(rows))
    assert len(df_clean) == 6
    assert "casa_lote" in set(df_clean["tipo_inmueble"])
    assert report["descartados_no_vivienda"] == 4
    assert report["desglose_descartados_no_vivienda"] == {
        "local": 1,
        "consultorio": 1,
        "lote": 1,
        "bodega": 1,
    }
    # El outlier de vivienda queda marcado (NO borrado)
    assert report["outliers_iqr_marcados"] == 1
    out_row = df_clean[df_clean["id_aviso_fuente"] == "v_out"].iloc[0]
    assert out_row["is_outlier_iqr"] == 1


def test_rule_6_approximate_dedup_keeps_richest_record_and_shields_nulls():
    rows = [
        # Mismo inmueble en dos fuentes: fincaraiz tiene más campos completos -> debe conservarse
        _make_row(
            id_aviso_fuente="fr_1",
            fuente="fincaraiz",
            municipio="Cúcuta",
            barrio="Prados del Este",
            precio=210_000_000.0,
            area_m2=52.0,
            habitaciones=3,
            url="https://www.fincaraiz.com.co/venta/cucuta/fr_1",
            estrato=4,
            antiguedad="1 a 8 años",
        ),
        _make_row(
            id_aviso_fuente="rb_1",
            fuente="rentabien",
            municipio="Cúcuta",
            barrio="Prados del Este",
            precio=210_000_000.0,
            area_m2=52.4,  # round(52.4) == 52
            habitaciones=3,
            url=None,
            estrato=None,
            antiguedad=None,
        ),
        # Dos inmuebles distintos con barrio=None e igual precio/área -> NO deben colisionar
        _make_row(
            id_aviso_fuente="nan_1",
            fuente="fincaraiz",
            municipio="Pamplona",
            barrio=None,
            precio=250_000_000.0,
            area_m2=90.0,
            habitaciones=3,
        ),
        _make_row(
            id_aviso_fuente="nan_2",
            fuente="bermudez",
            municipio="Pamplona",
            barrio=None,
            precio=250_000_000.0,
            area_m2=90.0,
            habitaciones=3,
        ),
        # Dos inmuebles distintos con habitaciones=None e igual barrio/precio/área -> NO deben colisionar
        _make_row(
            id_aviso_fuente="nhab_1",
            fuente="casaclick",
            municipio="Pamplona",
            barrio="El Zulia",
            precio=240_000_000.0,
            area_m2=80.0,
            habitaciones=None,
        ),
        _make_row(
            id_aviso_fuente="nhab_2",
            fuente="casaclick",
            municipio="Pamplona",
            barrio="El Zulia",
            precio=240_000_000.0,
            area_m2=80.0,
            habitaciones=None,
        ),
    ]
    df_clean, report = clean_listings_dataframe(pd.DataFrame(rows))
    assert report["duplicados_inter_fuente_eliminados"] == 1
    assert len(df_clean) == 5
    # Se conservó el registro más completo (fincaraiz) y ninguno de los NaN colisionó
    ids = set(df_clean["id_aviso_fuente"])
    assert "fr_1" in ids
    assert "rb_1" not in ids
    assert {"nan_1", "nan_2", "nhab_1", "nhab_2"}.issubset(ids)


def test_flag_iqr_outliers_respects_small_group_threshold_and_operation_split():
    df = pd.DataFrame(
        [
            # Grupo pequeño (n=3 < 4): nunca debe marcar outlier
            {"municipio": "pamplona", "operacion": "arriendo", "precio_m2": 10_000.0},
            {"municipio": "pamplona", "operacion": "arriendo", "precio_m2": 12_000.0},
            {"municipio": "pamplona", "operacion": "arriendo", "precio_m2": 90_000.0},
            # Grupo venta separado (valores 100x mayores que arriendo): ninguno es outlier entre sí
            {"municipio": "pamplona", "operacion": "venta", "precio_m2": 2_000_000.0},
            {"municipio": "pamplona", "operacion": "venta", "precio_m2": 2_200_000.0},
            {"municipio": "pamplona", "operacion": "venta", "precio_m2": 2_300_000.0},
            {"municipio": "pamplona", "operacion": "venta", "precio_m2": 2_400_000.0},
        ]
    )
    flags = flag_iqr_outliers(df)
    assert flags.sum() == 0


def test_run_cleaning_for_date_exports_interim_parquet_csv_and_quality_report(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    interim_dir = tmp_path / "interim"
    reports_dir = tmp_path / "reports"

    # Crear 1 archivo JSON mínimo de Rentabien (1 vivienda válida + 1 local no residencial)
    rb_dir = raw_dir / "rentabien" / "2026-11-21"
    rb_dir.mkdir(parents=True)
    payload = {
        "fuente": "rentabien",
        "fecha_captura": "2026-11-21",
        "municipio_consulta": "pamplona",
        "operacion_consulta": "venta",
        "data": [
            {
                "codpro": 9001,
                "city": "Pamplona",
                "city_code": 54518,
                "neighborhood": "Centro",
                "type": "APARTAMENTO",
                "biz": "VENTA",
                "biz_code": 2,
                "area_cons": 90,
                "area_lot": 90,
                "bedrooms": 3,
                "bathrooms": 2,
                "price": "270000000",
                "rent": 0,
                "saleprice": 270_000_000,
                "administration": 0,
                "parking": 1,
                "stratum": 3,
                "build_year": 2018,
                "status": 1,
                "status_name": "Disponible",
            },
            {
                "codpro": 9002,
                "city": "Pamplona",
                "city_code": 54518,
                "neighborhood": "Centro",
                "type": "LOCAL",
                "biz": "VENTA",
                "biz_code": 2,
                "area_cons": 45,
                "area_lot": 45,
                "bedrooms": 0,
                "bathrooms": 1,
                "price": "350000000",
                "rent": 0,
                "saleprice": 350_000_000,
                "administration": 0,
                "parking": 0,
                "stratum": 3,
                "build_year": 2010,
                "status": 1,
                "status_name": "Disponible",
            },
        ],
    }
    (rb_dir / "pamplona_venta_p01.json").write_text(json.dumps(payload), encoding="utf-8")

    summary = run_cleaning_for_date(
        capture_date="2026-11-21",
        raw_base_dir=raw_dir,
        interim_dir=interim_dir,
        reports_dir=reports_dir,
    )

    assert summary["total_registros_entrada"] == 2
    assert summary["descartados_no_vivienda"] == 1
    assert summary["total_registros_limpios"] == 1

    raw_pq = interim_dir / "avisos_crudos_parseados_2026-11-21.parquet"
    clean_pq = interim_dir / "avisos_limpios_2026-11-21.parquet"
    clean_csv = interim_dir / "avisos_limpios_2026-11-21.csv"
    report_json = reports_dir / "calidad_2026-11-21.json"

    assert raw_pq.exists()
    assert clean_pq.exists()
    assert clean_csv.exists()
    assert report_json.exists()

    df_loaded = pd.read_parquet(clean_pq)
    assert list(df_loaded.columns) == list(INTERIM_COLUMNS)
    assert len(df_loaded) == 1
    assert df_loaded.loc[0, "precio_m2"] == 3_000_000.0
    assert str(df_loaded["habitaciones"].dtype) == "Int64"
    assert pd.isna(df_loaded.loc[0, "administracion"])
