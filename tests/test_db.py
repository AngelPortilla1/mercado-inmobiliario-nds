"""
Pruebas unitarias para el esquema SQL y carga idempotente (Semana 4).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

from src.db.load import (
    init_database,
    load_dataframe_to_db,
    load_file_to_db,
    load_interim_directory,
    verify_database,
)


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "id_aviso_fuente": "A-100",
                "fuente": "fincaraiz",
                "url": "https://example.com/100",
                "operacion": "venta",
                "tipo_inmueble": "casa",
                "municipio": "pamplona",
                "codigo_dane": "54518",
                "barrio": "el camellon",
                "precio": 280_000_000.0,
                "administracion": None,
                "area_m2": 140.0,
                "habitaciones": 4,
                "banos": 3,
                "parqueaderos": 1,
                "estrato": 3,
                "antiguedad": "entre 10 y 20 años",
                "fecha_captura": "2026-11-21",
                "precio_m2": 2_000_000.0,
                "is_outlier_iqr": 0,
            },
            {
                "id_aviso_fuente": "A-101",
                "fuente": "bermudez",
                "url": "https://example.com/101",
                "operacion": "arriendo",
                "tipo_inmueble": "apartamento",
                "municipio": "pamplona",
                "codigo_dane": "54518",
                "barrio": None,
                "precio": 950_000.0,
                "administracion": 120_000.0,
                "area_m2": 65.0,
                "habitaciones": 2,
                "banos": 1,
                "parqueaderos": None,
                "estrato": None,
                "antiguedad": None,
                "fecha_captura": "2026-11-21",
                "precio_m2": 14_615.38,
                "is_outlier_iqr": 0,
            },
        ]
    )


def test_init_database_crea_esquema_y_municipios_dane(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    init_database(db_path=db_path)

    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {
            "dim_municipio",
            "dim_fuente",
            "dim_tipo_inmueble",
            "dim_barrio",
            "fact_aviso_captura",
        }.issubset(tables)

        municipios = conn.execute(
            "SELECT codigo_dane, nombre FROM dim_municipio"
        ).fetchall()
        assert len(municipios) == 7
        assert ("54518", "pamplona") in municipios
        assert ("54001", "cucuta") in municipios


def test_carga_idempotente_on_conflict_do_nothing(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    df = _sample_df()

    inserted_1 = load_dataframe_to_db(df, db_path=db_path)
    inserted_2 = load_dataframe_to_db(df, db_path=db_path)

    assert inserted_1 == 2
    assert inserted_2 == 0

    report = verify_database(db_path=db_path)
    assert report["foreign_key_violations"] == []
    assert report["table_counts"]["fact_aviso_captura"] == 2
    assert report["table_counts"]["dim_fuente"] == 2
    assert report["table_counts"]["dim_tipo_inmueble"] == 2
    # Solo A-100 tiene barrio no nulo
    assert report["table_counts"]["dim_barrio"] == 1


def test_serie_de_tiempo_permite_mismo_aviso_en_otra_fecha(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    df_w1 = _sample_df()
    df_w2 = _sample_df()
    df_w2["fecha_captura"] = "2026-11-28"

    assert load_dataframe_to_db(df_w1, db_path=db_path) == 2
    assert load_dataframe_to_db(df_w2, db_path=db_path) == 2

    report = verify_database(db_path=db_path)
    assert report["table_counts"]["fact_aviso_captura"] == 4
    assert report["by_date"] == [
        {"fecha_captura": "2026-11-21", "n": 2},
        {"fecha_captura": "2026-11-28", "n": 2},
    ]


def test_omite_barrio_vacio_y_municipio_desconocido(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    df = _sample_df()
    df.loc[1, "barrio"] = "   "
    bad_row = df.iloc[0].copy()
    bad_row["id_aviso_fuente"] = "BAD-999"
    bad_row["municipio"] = "bogota"
    bad_row["codigo_dane"] = "11001"
    df = pd.concat([df, pd.DataFrame([bad_row])], ignore_index=True)

    inserted = load_dataframe_to_db(df, db_path=db_path)
    assert inserted == 2

    report = verify_database(db_path=db_path)
    assert report["table_counts"]["dim_barrio"] == 1
    assert report["foreign_key_violations"] == []


def test_load_file_y_load_interim_directory(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    interim_dir = tmp_path / "interim"
    interim_dir.mkdir()

    parquet_path = interim_dir / "avisos_limpios_2026-11-21.parquet"
    _sample_df().to_parquet(parquet_path, index=False)

    res_dir = load_interim_directory(interim_dir=interim_dir, db_path=db_path)
    assert len(res_dir) == 1
    assert res_dir[0]["inserted"] == 2

    csv_path = tmp_path / "avisos_limpios_2026-11-28.csv"
    df_w2 = _sample_df()
    df_w2["fecha_captura"] = "2026-11-28"
    df_w2.to_csv(csv_path, index=False)

    res_csv = load_file_to_db(csv_path, db_path=db_path)
    assert res_csv["inserted"] == 2
    assert verify_database(db_path=db_path)["table_counts"]["fact_aviso_captura"] == 4
