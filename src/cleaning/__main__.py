"""Punto de entrada CLI para ejecutar el flujo de parseo y limpieza: `uv run python -m src.cleaning`."""

from src.cleaning.cleaner import main

if __name__ == "__main__":
    main()
