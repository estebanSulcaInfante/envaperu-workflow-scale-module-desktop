"""Cliente de solo lectura para compartir la balanza de Producción de E1.

Este adaptador no importa ``serial`` ni abre un puerto. Consulta el snapshot
HTTP que ya publica el proceso productivo y convierte cada timestamp de
medición en una identidad consumible una sola vez. La captura exige que
Estación 1 publique ``reading_id``/``sequence`` y acepte la reserva persistente
de propósito; sin ese arbitraje no hay captura E1.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class SharedScaleReadError(ValueError):
    """La lectura compartida no es apta para una captura de Inventario."""


def _parse_utc(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as error:
        raise SharedScaleReadError("La Estación 1 no entregó una fecha de medición válida") from error
    if parsed.tzinfo is None:
        raise SharedScaleReadError("La fecha de medición de Estación 1 no tiene zona horaria")
    return parsed.astimezone(timezone.utc)


def _weight_kg(value) -> str:
    try:
        weight = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise SharedScaleReadError("La Estación 1 no entregó un peso en kg válido") from error
    if not weight.is_finite() or weight < 0:
        raise SharedScaleReadError("La Estación 1 no entregó un peso válido en kg")
    return format(weight, ".3f")


class SharedProductionScaleReader:
    """Vista de solo lectura del lector singleton de Producción E1."""

    def __init__(self, station_url: str, *, freshness_seconds: float | None = None,
                 timeout_seconds: float = 1.0, opener=None, clock=None,
                 station_name: str = "Balanza de producción · PESAJE-PLANTA-01"):
        self.station_url = station_url.rstrip("/")
        self.freshness_seconds = None if freshness_seconds is None else float(freshness_seconds)
        self.timeout_seconds = float(timeout_seconds)
        self._opener = opener or urlopen
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.station_name = station_name
        self._lock = threading.Lock()
        self._latest: dict | None = None
        self._last_captured_reading: str | None = None
        self._last_captured_code: str | None = None
        self._start_requested = False

    @property
    def uses_serial(self) -> bool:
        return False

    @property
    def requires_print_arm(self) -> bool:
        """E1 debe armar el siguiente pesaje con una lectura posterior."""
        return True

    def start(self):
        """Pide al productor iniciar su listener una sola vez por arranque.

        E1 solo usa la API local del productor. Nunca abre COM ni reinicia el
        listener si ya está activo (hacerlo invalidaría el ticket vigente).
        """
        with self._lock:
            if self._start_requested:
                return False
            self._start_requested = True
        try:
            status = self._get_json("/api/balanza/status")
            if status.get("listening") is True:
                return False
            self._post_json("/api/balanza/iniciar-escucha", {})
            return True
        except SharedScaleReadError:
            # El productor puede estar iniciando o no estar disponible todavía;
            # el polling de la UI reflejará el estado sin bloquear el arranque.
            return False

    def close(self):
        """No hay socket serial ni hilo que cerrar."""
        return None

    def _get_json(self, path: str) -> dict:
        request = Request(
            f"{self.station_url}{path}",
            method="GET",
            headers={"Accept": "application/json", "Cache-Control": "no-cache"},
        )
        try:
            response = self._opener(request, timeout=self.timeout_seconds)
            raw = response.read()
            if hasattr(response, "__enter__"):
                response.__exit__(None, None, None)
            data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
            raise SharedScaleReadError("No se pudo consultar la balanza de producción de Estación 1") from error
        if not isinstance(data, dict):
            raise SharedScaleReadError("La Estación 1 devolvió un snapshot no válido")
        return data

    def _post_json(self, path: str, payload: dict) -> dict:
        request = Request(
            f"{self.station_url}{path}", method="POST",
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            data=json.dumps(payload, allow_nan=False).encode("utf-8"),
        )
        try:
            response = self._opener(request, timeout=self.timeout_seconds)
            raw = response.read()
            data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except HTTPError as error:
            try:
                body = json.loads(error.read().decode("utf-8"))
            except (ValueError, OSError):
                body = {}
            raise SharedScaleReadError(body.get("error", "La Estación 1 rechazó la reserva de lectura")) from error
        except (URLError, TimeoutError, OSError, ValueError) as error:
            raise SharedScaleReadError("No se pudo reservar la lectura de producción de Estación 1") from error
        if not isinstance(data, dict):
            raise SharedScaleReadError("La Estación 1 devolvió una reserva no válida")
        return data

    def _read_remote(self) -> dict:
        connection = self._get_json("/api/balanza/status")
        snapshot = self._get_json("/api/balanza/ultimo-peso")
        connected = connection.get("connected") is True
        listening = connection.get("listening") is True
        stable = snapshot.get("stable") is True
        received_at = snapshot.get("received_at_utc")
        weight = snapshot.get("peso_kg")
        reading_id = snapshot.get("reading_id") or snapshot.get("sequence")
        return {
            "connected": connected,
            "listening": listening,
            "stable": stable,
            "kg": _weight_kg(weight) if weight is not None else None,
            "received_at_utc": received_at,
            "reading_id": str(reading_id) if reading_id else None,
            "port": connection.get("port"),
            "baud_rate": connection.get("baud_rate"),
        }

    def _age_seconds(self, received_at: datetime) -> float:
        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return max(0.0, (now.astimezone(timezone.utc) - received_at).total_seconds())

    def current_ticket(self, *, allow_empty: bool = False) -> dict:
        """Devuelve el ticket actual sin reclamarlo ni aplicar edad humana.

        Es la referencia que se guarda al primer intento para impedir que una
        lectura vieja se asigne accidentalmente a la manga recién elegida.
        """
        reading = self._read_remote()
        if not (reading["connected"] and reading["listening"]):
            raise SharedScaleReadError("La balanza de producción E1 no está conectada")
        if not allow_empty and not reading["stable"]:
            raise SharedScaleReadError("Espere una lectura estable en kg de Estación 1")
        if allow_empty and not reading["reading_id"]:
            return {**reading, "received_at": None}
        if not reading["received_at_utc"] or not reading["reading_id"]:
            raise SharedScaleReadError("Estación 1 no entregó identidad de medición")
        received_at = _parse_utc(reading["received_at_utc"])
        if reading["kg"] is None or Decimal(reading["kg"]) <= 0:
            raise SharedScaleReadError("La Estación 1 no entregó un peso positivo en kg")
        return {**reading, "received_at": received_at}

    def status(self) -> dict:
        try:
            reading = self._read_remote()
            weight_positive = reading["kg"] is not None and Decimal(reading["kg"]) > 0
            available = bool(
                reading["connected"] and reading["listening"] and reading["stable"]
                and weight_positive and reading["received_at_utc"] and reading["reading_id"]
            )
            received_at = _parse_utc(reading["received_at_utc"]) if reading["received_at_utc"] else None
            stale = received_at is None or (
                self.freshness_seconds is not None
                and self._age_seconds(received_at) > self.freshness_seconds
            )
            available = available and not stale
            message = "Balanza de producción E1 lista; lectura en vivo." if available else (
                "Esperando una nueva lectura de la balanza." if not reading["received_at_utc"] or not reading["reading_id"]
                else "Espere una lectura estable en kg de Estación 1." if not reading["stable"] or not weight_positive
                else "Lectura de Estación 1 vencida; espere una medición fresca." if stale
                else "Estación 1 conectada; espere una lectura estable en kg."
            )
            reading = {**reading, "received_at_utc": received_at.isoformat().replace("+00:00", "Z") if received_at else None}
            with self._lock:
                self._latest = reading
            return {
                "modo": "accura",
                "nombre": self.station_name,
                "conectada": reading["connected"] and reading["listening"],
                "disponible": available,
                "base": "KG",
                "kg": reading["kg"] if not stale else None,
                "kg_en_vivo": reading["kg"] if not stale else None,
                "estable": reading["stable"],
                "mensaje": message,
                "reading_id": reading["reading_id"],
                "received_at_utc": reading["received_at_utc"],
                "source": "PESAJE-PLANTA-01/shared-read-only",
                "port": reading["port"],
                "baud_rate": reading["baud_rate"],
            }
        except SharedScaleReadError as error:
            return {
                "modo": "accura", "nombre": self.station_name, "disponible": False,
                "base": "KG", "kg": None, "kg_en_vivo": None, "estable": None,
                "mensaje": str(error), "reading_id": None,
                "received_at_utc": None, "source": "PESAJE-PLANTA-01/shared-read-only",
            }

    def snapshot_for(self, code: str, *, ttl_seconds: int = 30,
                     after_reading_id: str | None = None) -> dict:
        reading = self.current_ticket()
        received_at = reading["received_at"]
        if (
            self.freshness_seconds is not None
            and self._age_seconds(received_at) > self.freshness_seconds
        ):
            raise SharedScaleReadError("La lectura de Estación 1 caducó; repita con una medición fresca")
        token_reading_id = str(reading["reading_id"])
        if after_reading_id and token_reading_id == str(after_reading_id):
            raise SharedScaleReadError("Esperando una nueva lectura de la balanza.")
        with self._lock:
            if (token_reading_id == self._last_captured_reading
                    and code != self._last_captured_code):
                raise SharedScaleReadError("La lectura ya fue capturada; espere una medición fresca para la nueva manga")
        claim = self._post_json(
            "/api/balanza/lecturas/claim",
            {"reading_id": token_reading_id, "purpose": "INVENTARIO",
             "owner": "ESTACION-1-INV", "operation_id": f"E1-{code}"},
        )
        with self._lock:
            self._last_captured_reading = token_reading_id
            self._last_captured_code = code
        return {
            "token": f"E1-{uuid.uuid4().hex}",
            "codigo": code,
            "kg": reading["kg"],
            "base": "KG",
            "source": "PESAJE-PLANTA-01/shared-read-only",
            "reading_id": token_reading_id,
            "captured_at": received_at,
            "expires_at": self._clock().timestamp() + ttl_seconds,
            "claim_replayed": bool(claim.get("replayed")),
        }


__all__ = ["SharedProductionScaleReader", "SharedScaleReadError"]
