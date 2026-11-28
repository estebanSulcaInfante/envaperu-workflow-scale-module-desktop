"""Conexión de la mesa con la cuenta de dispositivo asignada en Central."""
import hashlib
import json
import os
import socket
import sqlite3
import uuid
from contextlib import closing
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from flask import jsonify, request

from mesa_logging import get_correlation_id
from mesa_scale import ScaleCaptureError, consume_capture, validate_capture


class CentralError(Exception):
    def __init__(self, message, status, details=None):
        super().__init__(message)
        self.status = status
        self.details = details or {}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class CentralStation:
    def __init__(self, url, token):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("La conexión con Central requiere una dirección HTTPS directa.")
        if not token:
            raise ValueError("Falta la credencial de Estación 2.")
        self.url = url.rstrip("/")
        self._token = token
        self._opener = build_opener(NoRedirect)

    @classmethod
    def from_environment(cls, url):
        return cls(url, os.environ.pop("MESA_CENTRAL_TOKEN", ""))

    def call(self, method, path, body=None, key=None):
        headers = {"Authorization": "Bearer " + self._token, "Content-Type": "application/json",
                   "X-Correlation-ID": get_correlation_id() or str(uuid.uuid4())}
        if key:
            headers["Idempotency-Key"] = str(key)
        req = Request(self.url + path, method=method, headers=headers,
                      data=json.dumps(body, allow_nan=False).encode() if body is not None else None)
        try:
            with self._opener.open(req, timeout=12) as res:
                return json.load(res), res.status
        except HTTPError as exc:
            details = {}
            with exc:
                try:
                    error = json.load(exc).get("error")
                    if isinstance(error, dict) and isinstance(error.get("details"), dict):
                        details = {k: error["details"][k] for k in ("zona_anterior", "zona_actual")
                                   if k in error["details"]}
                    error = error.get("message") if isinstance(error, dict) else error
                except (ValueError, AttributeError):
                    error = None
            status = exc.code if 400 <= exc.code < 600 else 502
            raise CentralError(error if isinstance(error, str) else "Central rechazó la operación.", status, details) from exc
        except (URLError, OSError, socket.timeout, ValueError) as exc:
            raise CentralError("Sin respuesta de Central. Reintenta la misma operación para consultar su resultado.", 503) from exc

    def label(self, code, area):
        return self.call("GET", "/" + area + "/etiqueta/" + quote(code, safe=""))[0]

    def reweigh_label(self, repesaje_id):
        return self.call(
            "GET", "/inventario/repesajes/" + quote(str(repesaje_id), safe="") + "/etiqueta"
        )[0]


def _measurement_envelope(db, path, data, key):
    """Congela el envío antes de la red. Un reintento conserva lectura y clave."""
    capture_payload = data.get("captura") if isinstance(data.get("captura"), dict) else {}
    token = (
        data.pop("scale_token", None)
        or capture_payload.get("scale_token")
        or capture_payload.get("token")
        or capture_payload.get("capture_token")
    )
    if not token or not isinstance(token, str):
        raise CentralError("Captura el peso estable de la balanza.", 409)
    code = data.get("codigo") if path.endswith(("pesajes", "repesajes")) else data.get("code")
    digest = hashlib.sha256(json.dumps([path, data, token], sort_keys=True).encode()).hexdigest()

    def field(payload, *names):
        for name in names:
            if name in payload:
                return payload[name]
        return None

    def same_intent(previous_payload):
        for names in (("code", "codigo"), ("request_id",), ("label_id", "labelId"), ("operation_id", "operationId")):
            previous_value = field(previous_payload, *names)
            current_value = field(data, *names)
            if (previous_value is None) != (current_value is None):
                return False
            if previous_value is not None and str(previous_value) != str(current_value):
                return False
        previous_weight = field(previous_payload, "net_kg", "bruto")
        current_weight = field(data, "net_kg", "bruto")
        try:
            return Decimal(str(previous_weight)) == Decimal(str(current_weight))
        except (InvalidOperation, TypeError, ValueError):
            return False

    def validate_new_capture(connection):
        expected = data.get("bruto") if path.endswith(("pesajes", "repesajes")) else data.get("net_kg")
        try:
            if not Decimal(str(expected)).is_finite():
                raise ValueError()
            capture = validate_capture(connection, token, code, expected_kg=expected)
        except (ScaleCaptureError, InvalidOperation, ValueError) as exc:
            raise CentralError("La captura no corresponde al peso o ha caducado. Vuelve a pesar.", 409) from exc
        if path == "/receive" and capture["base"] != "NT":
            raise CentralError("El retorno requiere el neto de la balanza.", 409)
        if path.endswith(("pesajes", "repesajes")) and capture["base"] == "NT" and data.get("confirmar_sin_tara_indicador") is not True and not (
                Decimal(str(data.get("tara", -1))) == 0 and data.get("confirmar_tara_cero") is True):
            raise CentralError("Confirma que la balanza está sin tarar.", 409)
        return capture

    with closing(sqlite3.connect(db, timeout=8)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute("SELECT * FROM mesa_envio_pesaje WHERE clave=?", (str(key),)).fetchone()
        if previous:
            previous_payload = json.loads(previous["contenido"])
            if previous["huella"] == digest:
                return previous_payload
            if path != "/receive":
                raise CentralError("La operación pendiente corresponde a otra medición.", 409)
            if same_intent(previous_payload):
                # A browser restart can lose the in-memory capture map while
                # localStorage retains request_id. Validate the fresh token,
                # then resend the exact frozen envelope; never replace its
                # attested capture or create a second Central operation.
                reserved = conn.execute("SELECT clave, huella FROM mesa_relectura_retorno WHERE token=?", (token,)).fetchone()
                if reserved is not None:
                    if reserved["clave"] != str(key) or reserved["huella"] != digest:
                        raise CentralError("La lectura ya pertenece a otra operación.", 409)
                    return previous_payload
                if conn.execute("SELECT 1 FROM mesa_envio_pesaje WHERE token=?", (token,)).fetchone():
                    raise CentralError("La lectura ya pertenece a otra operación.", 409)
                validate_new_capture(conn)
                consume_capture(conn, token)
                conn.execute("INSERT INTO mesa_relectura_retorno (token, clave, huella) VALUES (?,?,?)",
                             (token, str(key), digest))
                return previous_payload
            if field(previous_payload, "code", "codigo") == field(data, "code", "codigo") and field(previous_payload, "request_id") == field(data, "request_id"):
                raise CentralError(
                    "La clave persistida ya tiene otra medición. Se preparará una nueva intención para el ciclo actual.",
                    409,
                    {"code": "FROZEN_ENVELOPE_CONFLICT", "expected_net_kg": field(previous_payload, "net_kg", "bruto")},
                )
            raise CentralError("La operación pendiente corresponde a otra identidad.", 409)

        capture = validate_new_capture(conn)
        data["captura"] = {k: capture[k] for k in ("token", "codigo", "kg", "base", "captured_at")}
        try:
            conn.execute("INSERT INTO mesa_envio_pesaje VALUES (?,?,?,?)",
                         (str(key), token, digest, json.dumps(data)))
        except sqlite3.IntegrityError as exc:
            raise CentralError("La lectura ya pertenece a otra operación.", 409) from exc
        return data


def _enrich_state_receipts(db, result):
    """Add the station request id to Central receipts using the frozen envelope.

    Central's operation_id is UUIDv5 derived from the request id, while the
    station UI keeps the original UUIDv4. The local envelope is the durable
    correlation source; cycle_id is intentionally not used for this mapping.
    """
    if not isinstance(result, dict) or not isinstance(result.get("receipts"), list):
        return result
    operation_ids = {
        str(receipt.get("operation_id") or receipt.get("operationId"))
        for receipt in result["receipts"]
        if isinstance(receipt, dict) and (receipt.get("operation_id") or receipt.get("operationId"))
    }
    if not operation_ids:
        return result
    try:
        with closing(sqlite3.connect(db, timeout=8)) as conn:
            rows = []
            operation_list = list(operation_ids)
            for start in range(0, len(operation_list), 500):
                chunk = operation_list[start:start + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(conn.execute(
                    f"SELECT clave, contenido FROM mesa_envio_pesaje WHERE clave IN ({placeholders})",
                    chunk,
                ).fetchall())
    except sqlite3.OperationalError:
        return result
    by_operation = {}
    for operation_id, raw_content in rows:
        try:
            content = json.loads(raw_content)
        except (TypeError, ValueError):
            continue
        request_id = content.get("request_id") if isinstance(content, dict) else None
        if request_id:
            by_operation[str(operation_id)] = str(request_id)
    if not by_operation:
        return result
    enriched = []
    for receipt in result["receipts"]:
        if not isinstance(receipt, dict):
            enriched.append(receipt)
            continue
        operation_id = receipt.get("operation_id") or receipt.get("operationId")
        request_id = by_operation.get(str(operation_id)) if operation_id is not None else None
        if request_id and not (receipt.get("request_id") or receipt.get("receive_request_id")):
            enriched.append({**receipt, "request_id": request_id, "receive_request_id": request_id})
        else:
            enriched.append(receipt)
    return {**result, "receipts": enriched}


def bind_central(app, central):
    db = app.config["MESA_DB_PATH"]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS mesa_envio_pesaje "
                     "(clave TEXT PRIMARY KEY, token TEXT NOT NULL UNIQUE, huella TEXT NOT NULL, contenido TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS mesa_relectura_retorno "
                     "(token TEXT PRIMARY KEY, clave TEXT NOT NULL, huella TEXT NOT NULL)")

    @app.errorhandler(CentralError)
    def central_error(exc):
        return jsonify(error=str(exc), **exc.details), exc.status

    @app.before_request
    def central_operations():
        if not request.path.startswith("/api/mesa/"):
            return
        path = request.path.removeprefix("/api/mesa")
        if path.startswith(("/balanza", "/qr/", "/printer/", "/retornos/etiquetas/", "/inventario/etiquetas/")):
            return
        if path.startswith("/inventario/repesajes/") and (
            path.endswith((".svg", ".tspl", "/print", "/imprimir"))
        ):
            return
        if path not in {"/state", "/receive", "/unions"} and not path.startswith("/inventario/"):
            raise CentralError("Operación de estación desconocida.", 404)
        if request.method == "GET":
            query = request.args.to_dict(flat=True)
            if path == "/inventario/estado":
                if query and query != {"vista": "pendientes"}:
                    raise CentralError("Parámetro de vista no reconocido.", 400)
            forward_path = path
            if path == "/inventario/estado" and query.get("vista") == "pendientes":
                forward_path += "?vista=pendientes"
            result, status = central.call("GET", quote(forward_path, safe="/?=&"))
            if path == "/state":
                result = _enrich_state_receipts(db, result)
        else:
            data = request.get_json(silent=True) or {}
            if not isinstance(data, dict) or "captura" in data:
                raise CentralError("Solicitud de estación inválida.", 422)
            supplied = data.get("clave") or data.get("request_id")
            if path == "/unions":
                supplied = json.dumps(sorted(data.get("codes", [])))
            key = uuid.uuid5(uuid.NAMESPACE_URL, path + "|" + str(supplied)) if supplied else uuid.uuid4()
            if path in {"/receive", "/inventario/pesajes", "/inventario/repesajes"}:
                if not supplied:
                    raise CentralError("Falta la clave de confirmación.", 422)
                data = _measurement_envelope(db, path, data, key)
            result, status = central.call(request.method, quote(path, safe="/"), data, key)
        return jsonify(result), status
