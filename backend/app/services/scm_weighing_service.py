"""Connected SCM weighing coordinator; it never persists offline weighings."""

import json
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from flask import current_app

from app.models.scm_label_print_attempt import ScmLabelPrintAttempt
from app.models.station_identity import StationIdentity
from app.routes.balanza import get_last_scale_snapshot
from app.runtime.token_store import read_configured_station_token
from app.services.central_api_client import CentralApiClient, CentralApiError
from app.services.scm_prelabel_service import ScmLabelFormatError, ScmPrelabelService
from app.services.scale_arbitration import ScaleClaimConflict, claim_reading


class ScmWeighingLocalError(RuntimeError):
    def __init__(self, code, message, status=422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def parse_scm_label_id(raw_value):
    value = str(raw_value or "").strip()
    if ";" in value:
        raise ScmWeighingLocalError(
            "LEGACY_QR_NOT_ACCEPTED",
            "El QR posicional legacy no identifica una manga SCM.",
        )
    try:
        payload = json.loads(value)
    except json.JSONDecodeError:
        payload = {"label_id": value}
    if (
        not isinstance(payload, dict)
        or payload.get("type") not in (None, "SCM_MANGA_LABEL")
        or payload.get("v") not in (None, 1)
    ):
        raise ScmWeighingLocalError(
            "INVALID_SCM_QR", "El QR no corresponde a una etiqueta SCM."
        )
    try:
        return str(uuid.UUID(str(payload.get("label_id"))))
    except (TypeError, ValueError, AttributeError) as error:
        raise ScmWeighingLocalError(
            "INVALID_SCM_QR", "El QR no contiene un label_id UUID valido."
        ) from error


class ScmWeighingService:
    def __init__(self, *, client=None, printer=None, scale_snapshot=None):
        self.client = client
        self.printer = printer
        self.scale_snapshot = scale_snapshot

    @staticmethod
    def _station_id():
        identity = StationIdentity.query.one_or_none()
        value = identity.station_id if identity else current_app.config.get(
            "STATION_UUID"
        )
        if not value:
            raise ScmWeighingLocalError(
                "STATION_NOT_PROVISIONED",
                "La estacion no posee identidad central.",
                status=503,
            )
        return value

    @staticmethod
    def _operator_id():
        raw = current_app.config.get("SCM_OPERATOR_ID")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = None
        if not value or value <= 0:
            raise ScmWeighingLocalError(
                "SCM_OPERATOR_NOT_CONFIGURED",
                "Configure el operador autenticado del piloto SCM.",
                status=503,
            )
        return value

    @staticmethod
    def _central_client():
        configured = current_app.config.get("SCM_WEIGHING_CENTRAL_CLIENT")
        if configured is not None:
            return configured
        return CentralApiClient(
            origin=current_app.config["CENTRAL_ORIGIN"],
            token=read_configured_station_token(
                current_app._get_current_object()
            ),
            station_version=current_app.config.get(
                "STATION_APP_VERSION", "1.1.0-pilot"
            ),
            allow_insecure=current_app.config.get(
                "ALLOW_INSECURE_CENTRAL", False
            ),
        )

    def resolve(self, qr_value):
        value = str(qr_value or "").strip()
        is_code = len(value) <= 80 and re.fullmatch(r"[A-Z0-9]+-OT[0-9]+-M[0-9]+", value)
        label_id = None if is_code else parse_scm_label_id(value)
        if (
            current_app.config.get("ALLOW_LOCAL_SCM_DEMO")
            and label_id == "00000000-0000-4000-8000-000000000101"
        ):
            return {
                "can_weigh": True,
                "scanned_label_id": label_id,
                "demo_only": True,
                "manga": {
                    "codigo": "MNG-LOCAL-DEMO-001",
                    "op_ot": "OP-DEMO - OT-LOCAL-001",
                    "ot": {
                        "codigo": "OT-LOCAL-001",
                        "maquina": "Balanza simulada",
                        "turno": "DIA",
                    },
                    "trabajo_color": {
                        "codigo": "TC-LOCAL-001",
                        "estado": "EN_EJECUCION",
                        "orden_fabricacion": "OF-LOCAL-001",
                        "corrida": "OF-LOCAL-001-C01",
                        "color": "AZUL DEMO",
                    },
                    "asignacion_vigente": {
                        "maquinista": "Maquinista de prueba",
                    },
                    "fecha_operativa": "2026-08-13",
                    "maquinista": "Maquinista de prueba",
                    "pieza_color": "Pieza local de prueba",
                    "color": "AZUL DEMO",
                    "tipo": "NORMAL",
                    "cantidad_asignada_un": "100",
                    "tara_nominal_kg": "0.100",
                },
            }
        client = self.client or self._central_client()
        if is_code:
            result = client.resolve_scm_manga_code(value)
            label_id = parse_scm_label_id(result.get("label", {}).get("public_id"))
        else:
            result = client.resolve_scm_manga_label(label_id)
        image_path = result.get("manga", {}).get("imagen_path")
        if isinstance(image_path, str) and image_path.startswith("/api/"):
            origin = getattr(client, "origin", None) or current_app.config.get(
                "CENTRAL_ORIGIN"
            )
            if origin:
                result["manga"]["imagen_url"] = (
                    f"{str(origin).rstrip('/')}{image_path}"
                )
        result["scanned_label_id"] = label_id
        return result

    @staticmethod
    def _recover_completed_response(
        client,
        operation_id,
        *,
        response_key,
        expected_manga_id=None,
    ):
        """Recover an accepted central operation without replaying its payload."""
        try:
            recovered = client.get_scm_operation(operation_id)
        except CentralApiError as error:
            # A 404 means either that the operation was never committed or that
            # an older Central does not expose recovery. In both cases the
            # caller should preserve the normal MANGA_NOT_READY response.
            if error.state == "CENTRAL_INCOMPATIBLE":
                return None
            raise
        response = recovered.get("response") if isinstance(recovered, dict) else None
        entity = response.get(response_key) if isinstance(response, dict) else None
        if not isinstance(entity, dict):
            raise ScmWeighingLocalError(
                "OPERATION_RESULT_MISMATCH",
                "La operación recuperada no corresponde a este flujo de pesaje.",
                status=409,
            )
        recovered_manga_id = entity.get("manga_id")
        if (
            expected_manga_id
            and recovered_manga_id
            and str(recovered_manga_id) != str(expected_manga_id)
        ):
            raise ScmWeighingLocalError(
                "OPERATION_RESULT_MISMATCH",
                "La operación recuperada pertenece a otra manga.",
                status=409,
            )
        return response

    @staticmethod
    def _terminal_print_replay(operation_id, print_job_id):
        """Return a terminal local print result that must never auto-reprint."""
        attempts = ScmLabelPrintAttempt.query.filter_by(
            operation_id=operation_id,
            print_job_id=print_job_id,
        ).order_by(ScmLabelPrintAttempt.id.desc()).all()
        states = {attempt.result for attempt in attempts}
        if "EMISION_INCIERTA" in states:
            return {
                "result": "EMISION_INCIERTA",
                "recovered": True,
                "auto_reprint_blocked": True,
            }
        if states and states == {"IMPRESA"}:
            return {
                "result": "IMPRESA",
                "recovered": True,
                "already_printed": True,
            }
        return None

    def confirm(
        self,
        *,
        operation_id,
        label_id,
        motivo_desfase=None,
        cantidad_confirmada_un=None,
        motivo_cierre_parcial=None,
    ):
        try:
            operation_id = str(uuid.UUID(str(operation_id)))
            label_id = str(uuid.UUID(str(label_id)))
        except (TypeError, ValueError, AttributeError) as error:
            raise ScmWeighingLocalError(
                "INVALID_UUID", "La captura o etiqueta no posee UUID valido."
            ) from error
        client = self.client or self._central_client()
        context = client.resolve_scm_manga_label(label_id)
        manga_id = context.get("manga", {}).get("public_id")
        recovered_operation = False
        if not context.get("can_weigh"):
            confirmed = self._recover_completed_response(
                client,
                operation_id,
                response_key="weighing",
                expected_manga_id=manga_id,
            )
            if confirmed is None:
                raise ScmWeighingLocalError(
                    "MANGA_NOT_READY",
                    "Central indica que la manga no esta lista para pesarse.",
                    status=409,
                )
            recovered_operation = True
        else:
            snapshot = (
                self.scale_snapshot()
                if self.scale_snapshot is not None
                else get_last_scale_snapshot()
            )
            if snapshot.get("peso_kg") is None or not snapshot.get("stable"):
                raise ScmWeighingLocalError(
                    "SCALE_READING_UNSTABLE",
                    "F2 requiere una lectura NET estable de la balanza.",
                )
            if snapshot.get("reading_id"):
                try:
                    claim_reading(
                        reading_id=snapshot["reading_id"], purpose="PRODUCTION",
                        owner=current_app.config.get("STATION_CODE", "PESAJE-PLANTA-01"),
                        operation_id=operation_id,
                        weight_kg=f"{float(snapshot['peso_kg']):.3f}",
                        received_at_utc=snapshot["received_at_utc"].isoformat(),
                    )
                except ScaleClaimConflict as error:
                    raise ScmWeighingLocalError(
                        "SCALE_READING_CLAIMED",
                        "La lectura está reservada por otra operación; espere una medición fresca.",
                        status=409,
                    ) from error
            gross = Decimal(str(snapshot["peso_kg"])).quantize(Decimal("0.001"))
            payload = {
                "label_id": label_id,
                "capture_id": operation_id,
                "peso_bruto_kg": format(gross, "f"),
                "tara_kg": context["manga"]["tara_nominal_kg"],
                "tara_fuente": "TIPO_MANGA",
                "pesada_at": datetime.now(timezone.utc).isoformat(),
                "pesado_por_id": self._operator_id(),
                "reading_stable": True,
                "motivo_desfase": (motivo_desfase or "").strip() or None,
            }
            if cantidad_confirmada_un is not None:
                payload["cantidad_confirmada_un"] = cantidad_confirmada_un
            if motivo_cierre_parcial is not None:
                payload["motivo_cierre_parcial"] = (
                    str(motivo_cierre_parcial).strip() or None
                )
            confirmed = client.confirm_scm_manga_weighing(
                operation_id, payload
            )
        print_service = ScmPrelabelService(
            client=client,
            printer=self.printer,
        )
        print_job_id = confirmed["print_job_id"]
        print_result = (
            self._terminal_print_replay(operation_id, print_job_id)
            if recovered_operation else None
        )
        if recovered_operation and print_result is None:
            job = print_service.fetch(print_job_id)
            if job.get("status") == "PRINTED":
                print_result = {
                    "result": "IMPRESA",
                    "print_job": job,
                    "recovered": True,
                    "already_printed": True,
                }
            elif job.get("status") == "PARTIAL":
                print_result = {
                    "result": "PARCIAL",
                    "print_job": job,
                    "recovered": True,
                    "auto_reprint_blocked": True,
                }
        if print_result is None:
            try:
                print_result = print_service.print_job(
                    print_job_id,
                    operation_id=operation_id,
                    capture_id=operation_id,
                    manga_id=manga_id,
                )
            except ScmLabelFormatError as error:
                print_result = {
                    "result": "NOT_EMITTED",
                    "error_code": "PRINT_FORMAT_INVALID",
                    "error": str(error)[:500],
                    "print_job_id": print_job_id,
                    "expected_bytes": 0,
                    "bytes_written": 0,
                    "write_attempted": False,
                    "recoverable": True,
                    "retry_same_operation": True,
                    "auto_reprint_blocked": False,
                }
        return {
            "operation_id": operation_id,
            "confirmed": confirmed,
            "print_result": print_result,
            "recovered_operation": recovered_operation,
        }

    def record_control(
        self,
        *,
        operation_id,
        label_id,
    ):
        """Record one kg-only progress control and print its receipt."""
        try:
            operation_id = str(uuid.UUID(str(operation_id)))
            label_id = str(uuid.UUID(str(label_id)))
        except (TypeError, ValueError, AttributeError) as error:
            raise ScmWeighingLocalError(
                "INVALID_UUID", "El control o la etiqueta no posee UUID valido."
            ) from error

        client = self.client or self._central_client()
        context = client.resolve_scm_manga_label(label_id)
        manga_id = context.get("manga", {}).get("public_id")
        recovered_operation = False
        controlled = None
        if hasattr(client, "get_scm_operation"):
            controlled = self._recover_completed_response(
                client,
                operation_id,
                response_key="control",
                expected_manga_id=manga_id,
            )
        if controlled is not None:
            recovered_operation = True
        elif not context.get("can_register_weight_control"):
            raise ScmWeighingLocalError(
                "MANGA_NOT_READY",
                "Central indica que la manga no esta abierta para registrar controles.",
                status=409,
            )
        else:
            snapshot = (
                self.scale_snapshot()
                if self.scale_snapshot is not None
                else get_last_scale_snapshot()
            )
            if snapshot.get("peso_kg") is None or not snapshot.get("stable"):
                raise ScmWeighingLocalError(
                    "SCALE_READING_UNSTABLE",
                    "El control requiere una lectura estable de la balanza.",
                )
            if snapshot.get("reading_id"):
                try:
                    claim_reading(
                        reading_id=snapshot["reading_id"], purpose="PRODUCTION",
                        owner=current_app.config.get("STATION_CODE", "PESAJE-PLANTA-01"),
                        operation_id=operation_id,
                        weight_kg=f"{float(snapshot['peso_kg']):.3f}",
                        received_at_utc=snapshot["received_at_utc"].isoformat(),
                    )
                except ScaleClaimConflict as error:
                    raise ScmWeighingLocalError(
                        "SCALE_READING_CLAIMED",
                        "La lectura está reservada por otra operación; espere una medición fresca.",
                        status=409,
                    ) from error
            gross = Decimal(str(snapshot["peso_kg"])).quantize(Decimal("0.001"))
            payload = {
                "label_id": label_id,
                "capture_id": operation_id,
                "peso_bruto_kg": format(gross, "f"),
                "tara_kg": context["manga"]["tara_nominal_kg"],
                "tara_fuente": "TIPO_MANGA",
                "pesada_at": datetime.now(timezone.utc).isoformat(),
                "pesado_por_id": self._operator_id(),
                "reading_stable": True,
                "control_type": "AVANCE_KG",
            }
            controlled = client.record_scm_manga_weighing_control(
                operation_id, payload
            )
            recovered_operation = bool(controlled.get("idempotent_replay"))

        print_job_id = controlled.get("print_job_id")
        if not print_job_id:
            return {
                "operation_id": operation_id,
                **controlled,
                "recovered_operation": recovered_operation,
            }
        print_service = ScmPrelabelService(
            client=client,
            printer=self.printer,
        )
        print_result = (
            self._terminal_print_replay(operation_id, print_job_id)
            if recovered_operation else None
        )
        if recovered_operation and print_result is None:
            job = print_service.fetch(print_job_id)
            if job.get("status") == "PRINTED":
                print_result = {
                    "result": "IMPRESA",
                    "print_job": job,
                    "recovered": True,
                    "already_printed": True,
                }
            elif job.get("status") == "PARTIAL":
                print_result = {
                    "result": "PARCIAL",
                    "print_job": job,
                    "recovered": True,
                    "auto_reprint_blocked": True,
                }
        if print_result is None:
            print_result = print_service.print_job(
                print_job_id,
                operation_id=operation_id,
                capture_id=operation_id,
                manga_id=manga_id,
            )
        return {
            "operation_id": operation_id,
            **controlled,
            "print_result": print_result,
            "recovered_operation": recovered_operation,
        }

    def recover(self, operation_id):
        try:
            canonical = str(uuid.UUID(str(operation_id)))
        except (TypeError, ValueError, AttributeError) as error:
            raise ScmWeighingLocalError(
                "INVALID_UUID", "operation_id no es un UUID valido."
            ) from error
        client = self.client or self._central_client()
        return client.get_scm_operation(canonical)


def get_scm_weighing_service():
    configured = current_app.config.get("SCM_WEIGHING_SERVICE")
    return configured or ScmWeighingService()
