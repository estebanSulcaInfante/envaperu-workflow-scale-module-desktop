"""Impresión física explícita de stickers de la mesa mediante cola Windows RAW.

La vista previa/descarga no se considera impresión. El endpoint exige el nombre
de una cola seleccionada y solo informa éxito después de que Windows acepta el
trabajo RAW. Si falla después de comenzar la escritura, la emisión es incierta:
no se reintenta automáticamente para evitar duplicados físicos.
"""

from __future__ import annotations

import sqlite3
import json
from datetime import datetime, timezone

from flask import Response, current_app, jsonify, request

from mesa_inventory_sticker import render_sticker
from mesa_logging import log_event, log_peripheral_state
from qr_contract import compact_qr_value


class PrinterUnavailable(RuntimeError):
    """No hay una cola Windows seleccionable o no está disponible."""


class PrinterEmissionUncertain(RuntimeError):
    """La cola pudo aceptar bytes; repetir automáticamente sería inseguro."""


class MesaPrinterService:
    def __init__(self, driver=None):
        self._driver_override = driver

    def _driver(self):
        if self._driver_override is not None:
            return self._driver_override
        try:
            import win32print
        except ImportError as error:
            raise PrinterUnavailable("La cola Windows no está disponible en este equipo.") from error
        return win32print

    def available_printers(self):
        try:
            driver = self._driver()
        except PrinterUnavailable:
            return []
        try:
            rows = driver.EnumPrinters(driver.PRINTER_ENUM_LOCAL | driver.PRINTER_ENUM_CONNECTIONS, None, 2)
            return [row["pPrinterName"] for row in rows if self._ready_queue(row)]
        except Exception:
            return []

    @staticmethod
    def _ready_queue(row):
        model = (str(row.get("pPrinterName", "")) + " " + str(row.get("pDriverName", ""))).upper()
        # Windows may retain an installed queue after the USB cable is removed.
        unavailable = 0x1 | 0x2 | 0x8 | 0x10 | 0x40 | 0x80 | 0x1000 | 0x100000 | 0x400000
        return ("TSC" in model or "TSPL" in model) and not (
            row.get("Status", 0) & unavailable or row.get("Attributes", 0) & 0x400)

    def status(self):
        configured = current_app.config.get("MESA_PRINTER_NAME") or current_app.config.get("PRINTER_NAME")
        available = self.available_printers()
        log_peripheral_state("tsc", "queue_available" if available else "no_available_queue", available=bool(available))
        return {
            "available": available,
            "configured": configured,
            "connected": bool(configured and configured in available),
            "windows_queue": bool(available),
        }

    def print_tspl(self, tspl: str, printer_name: str):
        if not isinstance(printer_name, str) or not printer_name.strip():
            raise PrinterUnavailable("Seleccione una impresora Windows antes de imprimir.")
        printer_name = printer_name.strip()
        if not isinstance(tspl, str) or not tspl.strip():
            raise ValueError("El trabajo TSPL está vacío.")
        try:
            driver = self._driver()
            handle = driver.OpenPrinter(printer_name)
        except PrinterUnavailable:
            raise
        except Exception as error:
            raise PrinterUnavailable(f"No se pudo abrir la cola Windows {printer_name}.") from error

        doc_started = False
        page_started = False
        emission_possible = False
        try:
            try:
                if not self._ready_queue(driver.GetPrinter(handle, 2)):
                    raise PrinterUnavailable("La cola TSC no está disponible. Revisa la impresora.")
                driver.StartDocPrinter(handle, 1, ("ENVAPERU mesa sticker", None, "RAW"))
                doc_started = True
                driver.StartPagePrinter(handle)
                page_started = True
                emission_possible = True
                payload = tspl.encode("utf-8")
                written = driver.WritePrinter(handle, payload)
                if written != len(payload):
                    raise OSError("Windows recibió un trabajo TSPL incompleto")
                driver.EndPagePrinter(handle)
                page_started = False
                driver.EndDocPrinter(handle)
                doc_started = False
                log_event("print_job", physical_status="queued", category="printer")
                return {"status": "QUEUED", "printer_name": printer_name}
            except Exception as error:
                if emission_possible:
                    log_event("print_job", physical_status="uncertain", category="printer", retryable=False)
                    raise PrinterEmissionUncertain(
                        "La impresora pudo aceptar el sticker. Revise físicamente antes de reintentar."
                    ) from error
                raise PrinterUnavailable(f"La cola Windows rechazó el trabajo: {error}") from error
        finally:
            if page_started:
                try:
                    driver.EndPagePrinter(handle)
                except Exception:
                    pass
            if doc_started:
                try:
                    driver.EndDocPrinter(handle)
                except Exception:
                    pass
            try:
                driver.ClosePrinter(handle)
            except Exception:
                pass


def _db_path():
    return current_app.config["MESA_DB_PATH"]


def _print_attempt_connection():
    connection = sqlite3.connect(str(_db_path()), timeout=8)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS mesa_repesaje_prints (
            attempt_key TEXT PRIMARY KEY,
            repesaje_id TEXT NOT NULL,
            status TEXT NOT NULL,
            response_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    return connection


def _reserve_reweigh_print(repesaje_id, attempt_key):
    """Reserve one physical emission; STARTED is conservatively unknown."""
    if not isinstance(attempt_key, str) or not attempt_key.strip():
        raise ValueError("Falta print_key: cada intento de impresión debe identificarse explícitamente.")
    attempt_key = attempt_key.strip()
    connection = _print_attempt_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM mesa_repesaje_prints WHERE attempt_key = ?", (attempt_key,)
        ).fetchone()
        now = datetime.now(timezone.utc).isoformat()
        if row is not None:
            if row["repesaje_id"] != str(repesaje_id):
                raise ValueError("print_key ya pertenece a otro repesaje.")
            if row["status"] == "QUEUED":
                connection.commit()
                return {"status": "QUEUED", "response": json.loads(row["response_json"] or "{}"), "replayed": True}
            if row["status"] in {"STARTED", "UNKNOWN"}:
                connection.commit()
                return {"status": "UNKNOWN", "replayed": False}
            connection.execute(
                "UPDATE mesa_repesaje_prints SET status = 'STARTED', updated_at = ? WHERE attempt_key = ?",
                (now, attempt_key),
            )
        else:
            connection.execute(
                "INSERT INTO mesa_repesaje_prints (attempt_key, repesaje_id, status, created_at, updated_at) VALUES (?, ?, 'STARTED', ?, ?)",
                (attempt_key, str(repesaje_id), now, now),
            )
        connection.commit()
        return {"status": "STARTED", "attempt_key": attempt_key, "replayed": False}
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _finish_reweigh_print(attempt_key, status, response=None):
    connection = _print_attempt_connection()
    try:
        connection.execute(
            "UPDATE mesa_repesaje_prints SET status = ?, response_json = ?, updated_at = ? WHERE attempt_key = ?",
            (status, json.dumps(response or {}, ensure_ascii=False), datetime.now(timezone.utc).isoformat(), attempt_key),
        )
        connection.commit()
    finally:
        connection.close()


def _return_print_connection():
    connection = sqlite3.connect(str(_db_path()), timeout=8)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS mesa_retorno_prints (
            attempt_key TEXT PRIMARY KEY,
            codigo TEXT NOT NULL,
            status TEXT NOT NULL,
            response_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    return connection


def _reserve_return_print(codigo, attempt_key):
    """Reserve one return-label emission; replaying a key never prints twice."""
    if not isinstance(attempt_key, str) or not attempt_key.strip():
        raise ValueError("Falta print_key: cada impresión automática debe identificarse explícitamente.")
    attempt_key = attempt_key.strip()
    connection = _return_print_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM mesa_retorno_prints WHERE attempt_key = ?", (attempt_key,)
        ).fetchone()
        now = datetime.now(timezone.utc).isoformat()
        if row is not None:
            if row["codigo"] != str(codigo):
                raise ValueError("print_key ya pertenece a otro retorno.")
            if row["status"] == "QUEUED":
                connection.commit()
                return {"status": "QUEUED", "response": json.loads(row["response_json"] or "{}"), "replayed": True}
            if row["status"] in {"STARTED", "UNKNOWN"}:
                connection.commit()
                return {"status": "UNKNOWN", "replayed": False}
            connection.execute(
                "UPDATE mesa_retorno_prints SET status = 'STARTED', updated_at = ? WHERE attempt_key = ?",
                (now, attempt_key),
            )
        else:
            connection.execute(
                "INSERT INTO mesa_retorno_prints (attempt_key, codigo, status, created_at, updated_at) VALUES (?, ?, 'STARTED', ?, ?)",
                (attempt_key, str(codigo), now, now),
            )
        connection.commit()
        return {"status": "STARTED", "attempt_key": attempt_key, "replayed": False}
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _finish_return_print(attempt_key, status, response=None):
    connection = _return_print_connection()
    try:
        connection.execute(
            "UPDATE mesa_retorno_prints SET status = ?, response_json = ?, updated_at = ? WHERE attempt_key = ?",
            (status, json.dumps(response or {}, ensure_ascii=False), datetime.now(timezone.utc).isoformat(), attempt_key),
        )
        connection.commit()
    finally:
        connection.close()


def return_label_data(codigo: str):
    """Obtiene el retorno ya confirmado sin convertirlo en un pesaje nuevo."""
    central = current_app.extensions.get("mesa_central")
    if central is not None:
        value = central.label(codigo, "retornos")
        return dict(value) if value else None
    connection = sqlite3.connect(str(_db_path()))
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            """
            SELECT u.code AS codigo, u.label_id, u.piece AS pieza, u.color,
                   u.origins_json, r.net_kg AS neto, r.request_id AS receipt_operation_id
            FROM units u LEFT JOIN receipts r ON r.code = u.code
            WHERE u.code = ?
            """,
            (codigo,),
        ).fetchone()
        if row is None:
            return None
        value = {**dict(row), "zona": "Retorno de armado", "bruto": None, "tara": None}
        try:
            origins = json.loads(value.pop("origins_json") or "[]")
        except (TypeError, ValueError):
            origins = []
        value["es_union"] = isinstance(origins, list) and len(origins) >= 2
        value["qr_value"] = compact_qr_value(value["label_id"])
        return value
    finally:
        connection.close()


def _printer(app):
    service = app.extensions.get("mesa_printer_service")
    if service is None:
        service = MesaPrinterService()
        app.extensions["mesa_printer_service"] = service
    return service


def _error_response(error, preview_url):
    if isinstance(error, PrinterEmissionUncertain):
        return jsonify(
            error=str(error), code="EMISSION_UNCERTAIN", recoverable=True,
            safe_to_retry=False, preview_url=preview_url,
        ), 503
    if isinstance(error, PrinterUnavailable):
        return jsonify(
            error=str(error), code="PRINTER_UNAVAILABLE", recoverable=True,
            safe_to_retry=True, preview_url=preview_url,
        ), 503
    return jsonify(error=str(error), code="PRINTER_ERROR", recoverable=True, preview_url=preview_url), 500


def register_printer_routes(app):
    """Registra estado, previews de retorno y POSTs de impresión física."""
    _printer(app)

    @app.get("/api/mesa/printer/status")
    def printer_status():
        return jsonify(_printer(app).status())

    @app.post("/api/mesa/inventario/etiquetas/<codigo>/<kind>/print")
    @app.post("/api/mesa/inventario/etiquetas/<codigo>/<kind>/imprimir")
    def print_inventory_label(codigo, kind):
        if kind == "repesaje":
            return jsonify(error="El repesaje solo se imprime desde su snapshot repesaje_id"), 404
        central = app.extensions.get("mesa_central")
        if central is not None:
            unit = central.label(codigo, "inventario")
            unit = dict(unit) if unit else None
        else:
            from mesa_inventory import label_data
            unit = label_data(codigo, db_path=app.config["MESA_DB_PATH"])
        if unit is None:
            return jsonify(error="Identidad no encontrada"), 404
        payload = request.get_json(silent=True) or {}
        printer_name = payload.get("printer_name")
        preview = f"/api/mesa/inventario/etiquetas/{codigo}/{kind}.svg?formato=50x50"
        try:
            tspl = render_sticker(unit, kind, "50x50", "tspl", strict_qr=central is not None)
            result = _printer(app).print_tspl(tspl, printer_name)
            copies = 1 if kind == "identidad" else 2
            return jsonify(**result, copies=copies, codigo=codigo, kind=kind, preview_url=preview), 202
        except (ValueError, PrinterUnavailable, PrinterEmissionUncertain) as error:
            if isinstance(error, ValueError):
                return jsonify(error=str(error)), 422
            return _error_response(error, preview)

    @app.get("/api/mesa/inventario/repesajes/<repesaje_id>/etiqueta.<output>")
    def reweigh_label_media(repesaje_id, output):
        central = app.extensions.get("mesa_central")
        if central is not None:
            unit = central.reweigh_label(repesaje_id)
        else:
            from mesa_inventory import reweigh_label_data
            unit = reweigh_label_data(repesaje_id, db_path=app.config["MESA_DB_PATH"])
        if unit is None:
            return jsonify(error="Repesaje no encontrado"), 404
        try:
            content = render_sticker(
                unit, "repesaje", request.args.get("formato", "50x50"), output,
                strict_qr=central is not None,
            )
        except ValueError as error:
            return jsonify(error=str(error)), 422
        if output == "svg":
            return Response(content, mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})
        return Response(content.encode("utf-8"), mimetype="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{repesaje_id}-repesaje.tspl"', "Cache-Control": "no-store"})

    @app.post("/api/mesa/inventario/repesajes/<repesaje_id>/etiqueta/print")
    @app.post("/api/mesa/inventario/repesajes/<repesaje_id>/etiqueta/imprimir")
    def print_reweigh_label(repesaje_id):
        central = app.extensions.get("mesa_central")
        if central is not None:
            unit = central.reweigh_label(repesaje_id)
        else:
            from mesa_inventory import reweigh_label_data
            unit = reweigh_label_data(repesaje_id, db_path=app.config["MESA_DB_PATH"])
        if unit is None:
            return jsonify(error="Repesaje no encontrado"), 404
        payload = request.get_json(silent=True) or {}
        preview = f"/api/mesa/inventario/repesajes/{repesaje_id}/etiqueta.svg?formato=50x50"
        try:
            tspl = render_sticker(
                unit, "repesaje", "50x50", "tspl", strict_qr=central is not None,
            )
            reservation = _reserve_reweigh_print(repesaje_id, payload.get("print_key"))
            if reservation["status"] == "QUEUED":
                return jsonify(**reservation["response"], replayed=True), 202
            if reservation["status"] == "UNKNOWN":
                return jsonify(
                    error="El intento anterior quedó con emisión desconocida. Revise físicamente; no reimprima con la misma intención.",
                    code="EMISSION_UNCERTAIN", recoverable=True, safe_to_retry=False, preview_url=preview,
                ), 503
            attempt_key = reservation["attempt_key"]
            result = _printer(app).print_tspl(tspl, payload.get("printer_name"))
            response = {**result, "copies": 2, "repesaje_id": repesaje_id, "preview_url": preview}
            _finish_reweigh_print(attempt_key, "QUEUED", response)
            return jsonify(**response), 202
        except (ValueError, PrinterUnavailable, PrinterEmissionUncertain) as error:
            if isinstance(error, ValueError):
                return jsonify(error=str(error)), 422
            if "attempt_key" in locals() and isinstance(error, PrinterEmissionUncertain):
                _finish_reweigh_print(attempt_key, "UNKNOWN")
            elif "attempt_key" in locals() and isinstance(error, PrinterUnavailable):
                _finish_reweigh_print(attempt_key, "RETRYABLE")
            return _error_response(error, preview)

    @app.get("/api/mesa/retornos/etiquetas/<codigo>.<output>")
    def return_label(codigo, output):
        central = app.extensions.get("mesa_central")
        unit = return_label_data(codigo)
        if unit is None:
            return jsonify(error="Retorno no encontrado"), 404
        try:
            kind = "retorno" if unit.get("neto") is not None else "identidad"
            content = render_sticker(
                unit, kind, request.args.get("formato", "50x50"), output,
                strict_qr=central is not None,
            )
        except ValueError as error:
            return jsonify(error=str(error)), 422
        if output == "svg":
            return Response(content, mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})
        return Response(content.encode("utf-8"), mimetype="application/octet-stream")

    @app.post("/api/mesa/retornos/etiquetas/<codigo>/print")
    @app.post("/api/mesa/retornos/etiquetas/<codigo>/imprimir")
    def print_return_label(codigo):
        central = app.extensions.get("mesa_central")
        unit = return_label_data(codigo)
        if unit is None:
            return jsonify(error="Retorno no encontrado"), 404
        payload = request.get_json(silent=True) or {}
        preview = f"/api/mesa/retornos/etiquetas/{codigo}.svg?formato=50x50"
        print_key = payload.get("print_key")
        try:
            kind = "retorno" if unit.get("neto") is not None else "identidad"
            expected_kind = payload.get("expected_kind")
            if expected_kind is not None and expected_kind != kind:
                return jsonify(
                    error="La identidad cambió de tipo; no se imprimió una etiqueta de otra operación.",
                    code="LABEL_KIND_MISMATCH",
                ), 409
            expected_operation_id = payload.get("expected_operation_id")
            actual_operation_id = unit.get("receipt_operation_id") or unit.get("operation_id")
            if expected_operation_id and str(actual_operation_id or "") != str(expected_operation_id):
                return jsonify(
                    error="Este comprobante pertenece a un ciclo anterior; no se imprimió otra etiqueta.",
                    code="RECEIPT_CYCLE_MISMATCH",
                ), 409
            # Render/validate before reserving. A malformed label never
            # becomes STARTED/UNKNOWN and remains safely retryable.
            tspl = render_sticker(unit, kind, "50x50", "tspl", strict_qr=central is not None)
            reservation = _reserve_return_print(codigo, print_key) if print_key else None
            if reservation and reservation["status"] == "QUEUED":
                return jsonify(**reservation["response"], replayed=True), 202
            if reservation and reservation["status"] == "UNKNOWN":
                return jsonify(
                    error="El intento anterior quedó con emisión desconocida. Revise físicamente; reintente solo la impresión con una nueva intención.",
                    code="EMISSION_UNCERTAIN", recoverable=True, safe_to_retry=False, preview_url=preview,
                ), 503
            result = _printer(app).print_tspl(
                tspl,
                payload.get("printer_name"),
            )
            copies = 1 if kind == "identidad" else 2
            response = {**result, "copies": copies, "codigo": codigo, "kind": kind, "preview_url": preview, "print_key": print_key}
            if reservation:
                _finish_return_print(print_key, "QUEUED", response)
            return jsonify(**response), 202
        except (ValueError, PrinterUnavailable, PrinterEmissionUncertain) as error:
            if isinstance(error, ValueError):
                return jsonify(error=str(error)), 422
            if print_key and isinstance(error, PrinterEmissionUncertain):
                _finish_return_print(print_key, "UNKNOWN")
            elif print_key and isinstance(error, PrinterUnavailable):
                _finish_return_print(print_key, "RETRYABLE")
            return _error_response(error, preview)


__all__ = [
    "MesaPrinterService", "PrinterEmissionUncertain", "PrinterUnavailable",
    "register_printer_routes", "return_label_data",
]
