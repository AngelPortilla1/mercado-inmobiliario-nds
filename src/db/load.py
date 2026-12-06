"""
Módulo de base de datos y carga idempotente (Semana 4).
Permite crear/reconstruir la base SQLite desde sql/schema.sql, cargar
archivos limpios desde data/interim/ sin duplicar registros
(ON CONFLICT DO NOTHING) y verificar integridad referencial y conteos.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
from pathlib import Path
from typing import Any, Optional

import pandas as pd

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path("data/processed/mercado_inmobiliario_nds.db")
DEFAULT_SCHEMA_PATH = Path("sql/schema.sql")
DEFAULT_INTERIM_DIR = Path("data/interim")


def _clean_str(value: Any) -> Optional[str]:
    """Normaliza cadenas eliminando espacios y convirtiendo vacíos/NaN en None."""
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    return text if text else None


def _clean_float(value: Any) -> Optional[float]:
    """Convierte un valor numérico a float o None si es nulo/NaN."""
    if value is None or pd.isna(value):
        return None
    return float(value)


def _clean_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    """Convierte un valor numérico a int o devuelve default si es nulo/NaN."""
    if value is None or pd.isna(value):
        return default
    return int(value)


def _clean_date(value: Any) -> Optional[str]:
    """Normaliza fecha_captura a formato ISO YYYY-MM-DD."""
    if value is None or pd.isna(value):
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    return text[:10] if text else None


def init_database(
    db_path: Path = DEFAULT_DB_PATH,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
) -> None:
    """Inicializa el esquema estrella en SQLite."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = schema_path.read_text(encoding="utf-8")
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript(schema_sql)
        conn.commit()
    logger.info("Base de datos inicializada correctamente en: %s", db_path)


def _get_or_create_dim_id(
    conn: sqlite3.Connection,
    table: str,
    id_col: str,
    unique_cols: dict[str, Any],
) -> Optional[int]:
    """Obtiene el ID de una tabla de dimensión o lo inserta si no existe."""
    normalized: dict[str, Any] = {}
    for col, val in unique_cols.items():
        if isinstance(val, str):
            val = _clean_str(val)
        if val is None or pd.isna(val):
            return None
        normalized[col] = val

    cols = list(normalized.keys())
    vals = [normalized[c] for c in cols]
    placeholders = ", ".join(["?"] * len(cols))
    col_names = ", ".join(cols)

    conn.execute(
        f"INSERT INTO {table} ({col_names}) VALUES ({placeholders}) ON CONFLICT DO NOTHING",
        vals,
    )
    where_clause = " AND ".join([f"{c} = ?" for c in cols])
    cur = conn.execute(f"SELECT {id_col} FROM {table} WHERE {where_clause}", vals)
    row = cur.fetchone()
    return int(row[0]) if row else None


def load_dataframe_to_db(
    df: pd.DataFrame,
    db_path: Path = DEFAULT_DB_PATH,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
) -> int:
    """
    Carga un DataFrame limpio en fact_aviso_captura y sus dimensiones asociadas.
    Usa INSERT ... ON CONFLICT DO NOTHING para garantizar idempotencia.
    Devuelve el número de filas nuevas insertadas en fact_aviso_captura.
    """
    init_database(db_path=db_path, schema_path=schema_path)
    inserted = 0
    skipped_invalid = 0
    skipped_duplicates = 0

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")

        for _, row in df.iterrows():
            fecha_captura = _clean_date(row.get("fecha_captura"))
            id_aviso_fuente = _clean_str(row.get("id_aviso_fuente"))
            fuente_nombre = _clean_str(row.get("fuente"))
            operacion = _clean_str(row.get("operacion"))
            codigo_dane = _clean_str(row.get("codigo_dane"))
            municipio = _clean_str(row.get("municipio"))

            if not all([fecha_captura, id_aviso_fuente, fuente_nombre, operacion]):
                skipped_invalid += 1
                continue

            fuente_id = _get_or_create_dim_id(
                conn, "dim_fuente", "fuente_id", {"nombre": fuente_nombre}
            )
            cur = conn.execute(
                "SELECT municipio_id FROM dim_municipio WHERE codigo_dane = ? OR nombre = ?",
                (codigo_dane, municipio),
            )
            muni_row = cur.fetchone()
            if not muni_row or fuente_id is None:
                skipped_invalid += 1
                logger.warning(
                    "Registro omitido sin municipio/fuente válido: codigo_dane=%s municipio=%s fuente=%s",
                    codigo_dane,
                    municipio,
                    fuente_nombre,
                )
                continue
            municipio_id = int(muni_row[0])

            tipo_id = _get_or_create_dim_id(
                conn,
                "dim_tipo_inmueble",
                "tipo_id",
                {"nombre": _clean_str(row.get("tipo_inmueble"))},
            )
            barrio_id = _get_or_create_dim_id(
                conn,
                "dim_barrio",
                "barrio_id",
                {"municipio_id": municipio_id, "nombre": _clean_str(row.get("barrio"))},
            )

            insert_cur = conn.execute(
                """
                INSERT INTO fact_aviso_captura (
                    fecha_captura, fuente_id, id_aviso_fuente, municipio_id,
                    barrio_id, tipo_id, operacion, precio, administracion,
                    area_m2, habitaciones, banos, parqueaderos, estrato,
                    antiguedad, precio_m2, is_outlier_iqr, url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (fecha_captura, fuente_id, id_aviso_fuente) DO NOTHING
                """,
                (
                    fecha_captura,
                    fuente_id,
                    id_aviso_fuente,
                    municipio_id,
                    barrio_id,
                    tipo_id,
                    operacion,
                    _clean_float(row.get("precio")),
                    _clean_float(row.get("administracion")),
                    _clean_float(row.get("area_m2")),
                    _clean_int(row.get("habitaciones")),
                    _clean_int(row.get("banos")),
                    _clean_int(row.get("parqueaderos")),
                    _clean_int(row.get("estrato")),
                    _clean_str(row.get("antiguedad")),
                    _clean_float(row.get("precio_m2")),
                    _clean_int(row.get("is_outlier_iqr"), default=0),
                    _clean_str(row.get("url")),
                ),
            )
            if insert_cur.rowcount == 1:
                inserted += 1
            else:
                skipped_duplicates += 1

        conn.commit()

    logger.info(
        "Carga finalizada hacia %s -> procesados=%d, insertados=%d, duplicados_omitidos=%d, invalidos_omitidos=%d",
        db_path,
        len(df),
        inserted,
        skipped_duplicates,
        skipped_invalid,
    )
    return inserted


def read_interim_file(file_path: Path) -> pd.DataFrame:
    """Lee un archivo limpio de data/interim/ en formato Parquet o CSV."""
    suffix = file_path.suffix.lower()
    if suffix == ".parquet":
        return pd.read_parquet(file_path)
    if suffix == ".csv":
        return pd.read_csv(file_path, dtype={"codigo_dane": str, "id_aviso_fuente": str})
    raise ValueError(f"Formato no soportado para carga: {file_path}")


def load_file_to_db(
    file_path: Path,
    db_path: Path = DEFAULT_DB_PATH,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
) -> dict[str, Any]:
    """Carga un archivo Parquet/CSV específico hacia SQLite y retorna resumen."""
    df = read_interim_file(file_path)
    inserted = load_dataframe_to_db(df, db_path=db_path, schema_path=schema_path)
    return {
        "file": str(file_path),
        "rows_in_file": len(df),
        "inserted": inserted,
        "skipped_or_duplicates": len(df) - inserted,
    }


def load_interim_directory(
    interim_dir: Path = DEFAULT_INTERIM_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
    pattern: str = "avisos_limpios_*.parquet",
) -> list[dict[str, Any]]:
    """
    Carga en orden cronológico todos los archivos limpios encontrados en interim_dir.
    """
    files = sorted(interim_dir.glob(pattern))
    if not files and pattern.endswith(".parquet"):
        files = sorted(interim_dir.glob("avisos_limpios_*.csv"))

    results: list[dict[str, Any]] = []
    for file_path in files:
        results.append(load_file_to_db(file_path, db_path=db_path, schema_path=schema_path))
    return results


def verify_database(db_path: Path = DEFAULT_DB_PATH) -> dict[str, Any]:
    """
    Verifica integridad referencial (PRAGMA foreign_key_check) y extrae
    conteos por tabla, fecha de captura y segmento (municipio, operacion).
    """
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()

        counts = {}
        for table in (
            "dim_municipio",
            "dim_fuente",
            "dim_tipo_inmueble",
            "dim_barrio",
            "fact_aviso_captura",
        ):
            counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

        by_date = conn.execute(
            """
            SELECT fecha_captura, COUNT(*) AS n
            FROM fact_aviso_captura
            GROUP BY fecha_captura
            ORDER BY fecha_captura
            """
        ).fetchall()

        by_muni_op = conn.execute(
            """
            SELECT m.codigo_dane, m.nombre, f.operacion, COUNT(*) AS n
            FROM fact_aviso_captura f
            JOIN dim_municipio m USING (municipio_id)
            GROUP BY m.codigo_dane, m.nombre, f.operacion
            ORDER BY m.nombre, f.operacion
            """
        ).fetchall()

        by_source = conn.execute(
            """
            SELECT fu.nombre, COUNT(*) AS n
            FROM fact_aviso_captura f
            JOIN dim_fuente fu USING (fuente_id)
            GROUP BY fu.nombre
            ORDER BY n DESC
            """
        ).fetchall()

    return {
        "db_path": str(db_path),
        "foreign_key_violations": fk_violations,
        "table_counts": counts,
        "by_date": [{"fecha_captura": r[0], "n": r[1]} for r in by_date],
        "by_municipio_operacion": [
            {"codigo_dane": r[0], "municipio": r[1], "operacion": r[2], "n": r[3]}
            for r in by_muni_op
        ],
        "by_fuente": [{"fuente": r[0], "n": r[1]} for r in by_source],
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Carga idempotente de avisos limpios hacia SQLite (NSInmobilario)."
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=None,
        help="Ruta a un archivo Parquet o CSV específico para cargar.",
    )
    parser.add_argument(
        "--interim-dir",
        type=Path,
        default=DEFAULT_INTERIM_DIR,
        help="Directorio con archivos limpios (por defecto: data/interim).",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Ruta a la base de datos SQLite.",
    )
    parser.add_argument(
        "--schema",
        type=Path,
        default=DEFAULT_SCHEMA_PATH,
        help="Ruta al archivo schema.sql.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Solo verifica conteos e integridad sin cargar archivos.",
    )
    return parser


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )
    args = _build_arg_parser().parse_args()

    if not args.verify_only:
        if args.file is not None:
            res = [load_file_to_db(args.file, db_path=args.db, schema_path=args.schema)]
        else:
            res = load_interim_directory(
                interim_dir=args.interim_dir,
                db_path=args.db,
                schema_path=args.schema,
            )
        for item in res:
            logger.info("Resumen archivo: %s", item)

    report = verify_database(db_path=args.db)
    print("\n=== VERIFICACIÓN DE BASE DE DATOS ===")
    print(f"BD: {report['db_path']}")
    print(f"Violaciones FK: {len(report['foreign_key_violations'])}")
    print(f"Conteos por tabla: {report['table_counts']}")
    print("Conteos por fecha:")
    for row in report["by_date"]:
        print(f"  - {row['fecha_captura']}: {row['n']}")
    print("Conteos por municipio y operación:")
    for row in report["by_municipio_operacion"]:
        print(f"  - {row['municipio']} ({row['codigo_dane']}) | {row['operacion']}: {row['n']}")
    print("Conteos por fuente:")
    for row in report["by_fuente"]:
        print(f"  - {row['fuente']}: {row['n']}")


if __name__ == "__main__":
    main()
