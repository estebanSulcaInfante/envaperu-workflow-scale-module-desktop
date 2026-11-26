"""Entrada dedicada de Inventario de mesa para E1, sin COM local."""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

from waitress import create_server

from run_mesa_pilot import BACKEND, UI, station_app


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inventario de mesa compartido con Producción E1")
    parser.add_argument("--production-station-url", default="http://127.0.0.1:5050")
    parser.add_argument("--port", default=5196, type=int)
    parser.add_argument("--db", type=Path, default=BACKEND / "instance" / "e1-inventory.sqlite3")
    parser.add_argument("--shared-freshness-seconds", default=None, type=float)
    parser.add_argument("--central", help="URL HTTPS de Central; el token se toma solo de MESA_CENTRAL_TOKEN")
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args(argv)
    if not (UI / "e1.html").is_file():
        parser.exit(1, "Primero construya la interfaz E1 con vite.e1.mesa.config.js.\n")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    central = None
    if args.central:
        from mesa_central import CentralStation
        central = CentralStation.from_environment(args.central)
    app, _reader = station_app(
        args.db,
        central=central,
        shared_station_url=args.production_station_url,
        inventory_only=True,
        shared_freshness_seconds=args.shared_freshness_seconds,
    )
    if args.open_browser:
        webbrowser.open(f"http://127.0.0.1:{args.port}/inventario/mesa")
    create_server(app, host="127.0.0.1", port=args.port, map={}).run()


if __name__ == "__main__":
    main(sys.argv[1:])
