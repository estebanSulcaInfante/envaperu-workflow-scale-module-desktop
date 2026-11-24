"""Contrato QR v1 compartido por las etiquetas de Estación 2.

El contenido del código nunca contiene datos de operación. Central entrega el
``qr_value`` autoritativo; el piloto SQLite usa una identidad UUID estable de
su propio ámbito para poder reimprimir y volver a escanear la misma etiqueta.
"""

from __future__ import annotations

import json
import re
import uuid


_LABEL_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_PILOT_NAMESPACE = uuid.UUID("7a6b9c9d-12e4-4d6e-9a5b-0f4e6a7c8d90")


class QrContractError(ValueError):
    """El valor no es un QR compacto de etiqueta válido."""


def compact_qr_value(label_id: str) -> str:
    """Serializa exactamente ``{"v":1,"label_id":"<uuid>"}``."""
    try:
        normalized = str(uuid.UUID(str(label_id)))
    except (TypeError, ValueError, AttributeError) as error:
        raise QrContractError("label_id debe ser un UUID válido") from error
    return json.dumps(
        {"v": 1, "label_id": normalized},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )


def parse_compact_qr(value: str) -> str:
    """Valida un QR compacto sin aceptar contexto humano manipulable."""
    if not isinstance(value, str) or not value.strip():
        raise QrContractError("El QR está vacío")
    try:
        payload = json.loads(value)
    except json.JSONDecodeError as error:
        raise QrContractError("El QR no contiene JSON compacto") from error
    if not isinstance(payload, dict) or set(payload) != {"v", "label_id"} or payload.get("v") != 1:
        raise QrContractError("El QR debe contener únicamente v y label_id")
    label_id = payload.get("label_id")
    if not isinstance(label_id, str) or not _LABEL_ID_RE.fullmatch(label_id.strip()):
        raise QrContractError("El QR no contiene un label_id UUID válido")
    return str(uuid.UUID(label_id.strip()))


def pilot_label_id(scope: str, code: str) -> str:
    """Devuelve una identidad determinista y aislada del piloto SQLite."""
    if not isinstance(scope, str) or not scope.strip() or not isinstance(code, str) or not code.strip():
        raise QrContractError("El ámbito y código del piloto son obligatorios")
    return str(uuid.uuid5(_PILOT_NAMESPACE, f"{scope.strip()}:{code.strip()}"))


def qr_value_for(*, label_id=None, qr_value=None, local_scope=None, code=None) -> str:
    """Obtiene el QR autoritativo o la identidad persistida del piloto.

    ``qr_value`` nunca se sustituye en modo central: el caller debe omitir
    ``local_scope`` para que la falta sea un error explícito.
    """
    if qr_value is not None:
        parsed_id = parse_compact_qr(qr_value)
        supplied = str(qr_value).strip()
        if label_id is not None:
            try:
                supplied_label_id = str(uuid.UUID(str(label_id)))
            except (TypeError, ValueError, AttributeError) as error:
                raise QrContractError("label_id debe ser un UUID válido") from error
            if supplied_label_id != parsed_id:
                raise QrContractError("qr_value no corresponde al label_id")
        # Central's authoritative bytes are retained. Station 1 emits the
        # same compact contract with sorted keys; readers accept either key
        # order while never accepting extra fields.
        return supplied
    if local_scope is None:
        raise QrContractError("Central no entregó qr_value para la etiqueta")
    return compact_qr_value(label_id or pilot_label_id(local_scope, code))


__all__ = [
    "QrContractError", "compact_qr_value", "parse_compact_qr",
    "pilot_label_id", "qr_value_for",
]
