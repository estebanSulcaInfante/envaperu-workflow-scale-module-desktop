"""Fetch and print central PREPESAJE jobs without creating local weighings."""

import json
import hashlib
import base64
import io
import os
import re
import textwrap
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html import escape
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import qrcode
from qrcode.constants import ERROR_CORRECT_L
from flask import current_app, has_app_context

from app import db
from app.models.scm_label_print_attempt import ScmLabelPrintAttempt
from app.models.station_identity import StationIdentity
from app.runtime.token_store import read_configured_station_token
from app.services.central_api_client import CentralApiClient
from app.services.printer_service import get_printer_service


# Code 128-B is intentionally local: the integrated renderer must not import
# gallery/sample code from .codex-tmp or another worktree.
_CODE128_B_PATTERNS = [
    '212222','222122','222221','121223','121322','131222','122213','122312','132212','221213','221312','231212','112232','122132','122231','113222','123122','123221','223211','221132','221231','213212','223112','312131','311222','321122','321221','312212','322112','322211','212123','212321','232121','111323','131123','131321','112313','132113','132311','211313','231113','231311','112133','112331','132131','113123','113321','133121','313121','211331','231131','213113','213311','213131','311123','311321','331121','312113','312311','332111','314111','221411','431111','111224','111422','121124','121421','141122','141221','112214','112412','122114','122411','142112','142211','241211','221114','413111','241112','134111','111242','121142','121241','114212','124112','124211','411212','421112','421211','212141','214121','412121','111143','111341','131141','114113','114311','411113','411311','113141','114131','311141','411131','211412','211214','211232','2331112',
]


def _code128_b_bars(value, origin=0, y=272, height=64):
    data = [ord(char) - 32 for char in str(value)]
    if any(code < 0 or code > 95 for code in data):
        raise ValueError("Code 128-B no soporta el código de manga")
    checksum = (104 + sum(code * (index + 1) for index, code in enumerate(data))) % 103
    symbols = [_CODE128_B_PATTERNS[index] for index in [104, *data, checksum, 106]]
    width = sum(sum(int(digit) for digit in symbol) for symbol in symbols)
    module = next((candidate for candidate in (2, 1) if width * candidate + 2 * (10 * candidate + 3) <= 400), None)
    if module is None:
        raise ValueError("El código de manga excede el ancho imprimible de 50 × 50 mm")
    total = width * module
    cursor = origin + (400 - total) // 2
    bars = []
    for symbol in symbols:
        for index, digit in enumerate(symbol):
            span = int(digit) * module
            if index % 2 == 0:
                bars.append((cursor, y, span, height))
            cursor += span
    return bars


def _safe(value, limit=32):
    return str(value or "").replace('"', "'")[:limit]


def _tspl_quoted(value, limit=600):
    return (
        str(value or "")[:limit]
        .replace("\\", "\\\\")
        # QRCODE data uses TSC's bracket escape for embedded double quotes.
        .replace('"', '\\[\"]')
    )


def _station_timezone(name):
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == "America/Lima":
            return timezone(timedelta(hours=-5), name)
        raise


class ScmLabelFormatError(ValueError):
    """A label failed validation before any printer bytes were sent."""


class ScmPrelabelService:
    LEFT_X = 24
    RIGHT_X = 464
    STICKER_WIDTH = 400
    LABEL_HEIGHT_DOTS = 400
    LEGACY_POST_NAME_MAX_LINES = 4
    LEGACY_POST_SVG_ORDER_Y = 337
    LEGACY_POST_SVG_ORDER_EXTENT = 12
    TOP_BAR_Y = 14
    TEXT_START_Y = 18
    LINE_HEIGHT = 13
    QR_MODULE_DOTS = 4
    QR_QUIET_ZONE_MODULES = 4
    QR_GAP_Y = QR_MODULE_DOTS * QR_QUIET_ZONE_MODULES
    COMPACT_LAYOUT_VERSIONS = {
        "PREPESAJE_TSPL_4",
        "PREPESAJE_TSPL_5",
    }
    # SVG coordinates are printer dots, but TSPL font "0" receives points.
    # Keeping both units separate prevents 16/24 preview dots from becoming
    # physically oversized 16/24-point text on the 203 dpi TE200.
    COMPACT_GENERAL_DOTS = 16
    # Preview counterpart of built-in TSPL font "2" (12 x 20 dots).
    COMPACT_MANGA_DOTS = 20
    PRINTER_DPI = 203
    E1_PHYSICAL_WIDTH = 864
    E1_PHYSICAL_HEIGHT = 382
    E1_PHYSICAL_GAP = 45
    COMPACT_MANGA_CODE_X = 75
    COMPACT_ROW_START_Y = 40
    COMPACT_LINE_HEIGHT = 17
    COMPACT_SEPARATOR_Y = 224
    COMPACT_QR_Y = 240
    STATUS_BAND_Y = 365
    STATUS_BAND_HEIGHT = 29
    STATUS_TEXT_Y = 370

    @classmethod
    def _dots_to_tspl_points(cls, dots):
        return max(1, round(dots * 72 / cls.PRINTER_DPI))

    def __init__(self, *, client=None, printer=None):
        self.client = client
        self.printer = printer

    @staticmethod
    def _station_id():
        identity = StationIdentity.query.one_or_none()
        if identity is not None:
            return identity.station_id
        configured = current_app.config.get("STATION_UUID")
        if not configured:
            raise RuntimeError("La estacion no posee STATION_UUID")
        return configured

    @staticmethod
    def _central_client():
        configured = current_app.config.get("SCM_PRELABEL_CENTRAL_CLIENT")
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

    def fetch(self, print_job_id):
        client = self.client or self._central_client()
        return client.get_scm_print_job(self._station_id(), print_job_id)

    def list_jobs(self, *, status="PENDING", limit=20):
        client = self.client or self._central_client()
        return client.list_scm_print_jobs(
            self._station_id(),
            status=status,
            limit=limit,
        )

    @staticmethod
    def _order_row(payload):
        if payload.get("of_ot"):
            return "OF/OT", payload["of_ot"]
        if payload.get("oa_ot"):
            return "OA/OT", payload["oa_ot"]
        return "OP/OT", payload.get("op_ot")

    @staticmethod
    def _qr_text(payload):
        qr_payload = payload["qr"]
        template = payload.get("template") or {}
        if template.get("qr_contract") != "LABEL_REF_V1":
            return json.dumps(
                qr_payload,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
        return json.dumps(
            {
                "v": 1,
                "label_id": qr_payload["label_id"],
            },
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _document_type(payload):
        if payload.get("document_type"):
            return str(payload["document_type"]).upper()
        return str((payload.get("qr") or {}).get("label_type") or "PREPESAJE").upper()

    @classmethod
    def _requires_qr(cls, payload):
        return cls._document_type(payload) == "PREPESAJE"

    @classmethod
    def _qr_code(cls, payload):
        qr = qrcode.QRCode(
            error_correction=ERROR_CORRECT_L,
            box_size=cls.QR_MODULE_DOTS,
            border=0,
        )
        qr.add_data(cls._qr_text(payload))
        qr.make(fit=True)
        return qr

    @classmethod
    def _rows(cls, payload, printed_at):
        order_label, order_ot = cls._order_row(payload)
        rows = [
            ("MANGA", payload["codigo_manga"]),
            (order_label, order_ot),
            ("IMP.", printed_at),
            ("F.OT ORIG.", payload["fecha_ot"]),
            ("MAQ.ORIG.", payload["maquinista"]),
            ("PZA.", payload["pieza_color"]),
            ("COLOR", payload["color"]),
            ("TIPO", payload["tipo_manga"]),
            ("CANT.", payload["cantidad_planificada_un"]),
        ]
        return rows

    @classmethod
    def _uses_compact_layout(cls, payload):
        return (payload.get("template") or {}).get("version") in (
            cls.COMPACT_LAYOUT_VERSIONS
        )

    @classmethod
    def _compact_rows(cls, payload, printed_at):
        theoretical_kg = payload.get("kg_teoricos")
        if theoretical_kg is None:
            theoretical_kg = payload.get("kg_estimados")
        rows = [
            ("PZA", payload.get("pieza") or payload.get("pieza_color")),
            ("COLOR", payload.get("color")),
            (None, None),
        ]
        if payload.get("op"):
            rows.append(("OP", payload["op"]))
        rows.extend([
            ("MAQUINA", payload.get("maquina")),
            ("TIPO MANGA", payload.get("tipo_manga")),
            ("TURNO", payload.get("turno")),
            ("F.OT ORIG.", payload.get("fecha_ot")),
            ("OPE", payload.get("operador") or payload.get("maquinista")),
            ("IMP", printed_at),
            (
                "KG TEORICOS",
                f"{theoretical_kg} kg" if theoretical_kg is not None else None,
            ),
        ])
        return rows

    @staticmethod
    def _display_operational_datetime(payload, printed_at):
        raw_date = str(payload.get("fecha_ot") or "")
        try:
            operational_date = datetime.fromisoformat(raw_date).strftime(
                "%d/%m/%Y"
            )
        except ValueError:
            operational_date = raw_date
        time_value = str(printed_at or "").split(" ")[-1]
        return f"F.OT: {operational_date}  HORA: {time_value}"

    @staticmethod
    def _display_kg(value):
        """Reduce printed precision without changing the stored measurement."""
        if value is None:
            return None
        try:
            return format(
                Decimal(str(value)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
                "f",
            )
        except (InvalidOperation, ValueError):
            return str(value)

    @classmethod
    def _weight_values(cls, payload):
        document_type = cls._document_type(payload)
        is_final = document_type == "POSTPESAJE"
        historical_without_count = (
            is_final
            and payload.get("source_historical_manga_id")
            and not payload.get("cantidad_confirmada_un")
        )
        template_version = (payload.get("template") or {}).get("version")
        quantity_source = payload.get("fuente_cantidad")
        if not is_final:
            quantity_label = "CONTEO ACUMULADO"
        elif quantity_source == "PLAN_CONFIRMADO_POR_PESAJE":
            quantity_label = "CONTEO TEORICO"
        elif quantity_source in {
            "RESPONSABLE_ARMADO",
            "CIERRE_PARCIAL_SUPERVISADO",
            "CORRECCION_AUTORIZADA",
        }:
            quantity_label = "CONTEO CONFIRMADO"
        elif template_version == "POSTPESAJE_TSPL_5":
            # Los artefactos v5 creados antes de publicar fuente_cantidad
            # continúan legibles. En ausencia de evidencia explícita, el
            # cierre normal se presenta como teórico y no como conteo físico.
            quantity_label = (
                "CONTEO CONFIRMADO"
                if payload.get("cierre_parcial") or payload.get("oa_ot")
                else "CONTEO TEORICO"
            )
        else:
            # Compatibilidad con etiquetas anteriores que no publicaban la
            # procedencia del valor de unidades.
            quantity_label = "CONTEO FINAL"
        fabricated_theoretical = payload.get("peso_fabricado_teorico_kg")
        if fabricated_theoretical is None and template_version not in {
            "POSTPESAJE_TSPL_5",
            "POSTPESAJE_TSPL_6",
        }:
            fabricated_theoretical = payload.get("kg_produccion_ot")
        return {
            "title": (
                "MANGA CERRADA"
                if is_final else "MANGA ABIERTA"
            ),
            "net_label": (
                "PESO NETO FINAL (kg)"
                if is_final else "PESO NETO REAL (kg)"
            ),
            "net": cls._display_kg(
                payload.get("peso_neto_real_kg") or payload.get("kg_fisico")
            ),
            "contribution_label": (
                "APORTE ULTIMO TRAMO (kg)"
                if is_final else "APORTE DESDE CONTROL ANTERIOR (kg)"
            ),
            "contribution": cls._display_kg(
                payload.get("aporte_desde_control_anterior_kg")
            ) if not historical_without_count else "-",
            "quantity_label": quantity_label,
            "quantity": (
                payload.get("cantidad_confirmada_un")
                if is_final else payload.get("cantidad_acumulada_un")
            ),
            "fabricated_theoretical": cls._display_kg(
                fabricated_theoretical
            ),
            "shows_units": (
                False
                if historical_without_count
                else payload.get("cantidad_acumulada_un") is not None
                or is_final
            ),
        }

    @staticmethod
    def _snapshot_text(value):
        return isinstance(value, str) and bool(value.strip())

    @classmethod
    def _versioned_post_fields(cls, payload):
        """Read only the v1 product snapshot; never split legacy strings."""
        if "identidad_producto" not in payload or payload.get("identidad_producto") is None:
            return None
        identity = payload["identidad_producto"]
        if not isinstance(identity, dict) or identity.get("version") != 1:
            raise ValueError("identidad_producto v1 invalida")
        if identity.get("mode") not in {"CATALOG_SNAPSHOT", "LEGACY_MANGA_SNAPSHOT"}:
            raise ValueError("identidad_producto mode invalido")
        if not cls._snapshot_text(identity.get("captured_at")):
            raise ValueError("identidad_producto captured_at invalido")
        if not isinstance(identity.get("provenance"), dict) or not identity["provenance"]:
            raise ValueError("identidad_producto provenance invalida")
        if "bindings" in identity and not isinstance(identity["bindings"], dict):
            raise ValueError("identidad_producto bindings invalida")
        if identity["mode"] == "LEGACY_MANGA_SNAPSHOT":
            # Legacy manga snapshots never become a fabricated PZ. They stay
            # on the historical renderer, even when color/variant snapshots
            # are available for audit.
            if identity.get("pieza") is not None:
                raise ValueError("identidad_producto pieza invalida para LEGACY_MANGA_SNAPSHOT")
            color = identity.get("color")
            if not isinstance(color, dict) or color.get("source") != "MANGA_SNAPSHOT":
                raise ValueError("identidad_producto color invalido")
            color_name = color.get("nombre")
            if color_name is not None and not cls._snapshot_text(color_name):
                raise ValueError("identidad_producto color invalido")
            variante = identity.get("variante")
            if not isinstance(variante, dict) or variante.get("source") != "MANGA_SNAPSHOT":
                raise ValueError("identidad_producto variante invalida")
            if variante.get("sku") is not None and not cls._snapshot_text(variante.get("sku")):
                raise ValueError("identidad_producto variante invalida")
            if variante.get("catalog_version") is not None and not cls._snapshot_text(variante.get("catalog_version")):
                raise ValueError("identidad_producto variante invalida")
            if variante.get("catalog_version_source") != "SCM_ARTICULO" or not cls._snapshot_text(variante.get("nombre")):
                raise ValueError("identidad_producto variante invalida")
            return None
        pieza = identity.get("pieza")
        color = identity.get("color")
        if not isinstance(pieza, dict) or not all(pieza.get(key) for key in ("id", "version")):
            raise ValueError("identidad_producto pieza invalida")
        if not cls._snapshot_text(pieza.get("nombre")):
            raise ValueError("identidad_producto pieza.nombre invalido")
        if not isinstance(color, dict) or color.get("source") != "MANGA_SNAPSHOT":
            raise ValueError("identidad_producto color invalido")
        if not cls._snapshot_text(color.get("nombre")):
            raise ValueError("identidad_producto color.nombre invalido")
        fields = {"PZ": pieza["nombre"].strip(), "COLOR": color["nombre"].strip()}
        variante = identity.get("variante")
        if not isinstance(variante, dict) or variante.get("source") != "MANGA_SNAPSHOT":
            raise ValueError("identidad_producto variante invalida")
        if not all(variante.get(key) for key in ("sku", "catalog_version")):
            raise ValueError("identidad_producto variante incompleta")
        if not cls._snapshot_text(variante.get("nombre")):
            raise ValueError("identidad_producto variante.nombre invalido")
        variant_name = variante["nombre"].strip()
        if variant_name != f'{fields["PZ"]} {fields["COLOR"]}':
            fields["VAR"] = variant_name
        return fields

    @classmethod
    def _structured_post_fields(cls, payload):
        """Return v1 snapshot fields only; legacy payloads stay on old layout."""
        return cls._versioned_post_fields(payload)

    @classmethod
    def _structured_post_identity_lines(cls, payload):
        fields = cls._structured_post_fields(payload)
        if not fields:
            return None
        lines = []
        for label, value in fields.items():
            # PZ/COLOR retain the native font-2 geometry. VAR is an audit
            # qualifier only: use the smaller native font-1 and its wider
            # 43-character column, without SKU/PC identifiers or truncation.
            is_variant = label == "VAR"
            value_width = 43 if is_variant else 31 - len(label) - 2
            wrapped = textwrap.wrap(
                value,
                width=value_width,
                break_long_words=False,
                break_on_hyphens=False,
                replace_whitespace=False,
                drop_whitespace=True,
            )
            if not wrapped or any(len(part) > value_width for part in wrapped):
                raise ValueError(f"Campo {label} excede la columna fisica disponible")
            lines.append((label, wrapped, 14 if is_variant else 22, 1 if is_variant else 2))
        if sum(len(parts) for _, parts, _, _ in lines) > 6:
            raise ValueError("Identidad PZ/COLOR excede la altura fisica disponible")
        return lines

    @classmethod
    def _structured_post_column_values(cls, payload, values, order_context):
        identity_lines = cls._structured_post_identity_lines(payload)
        if identity_lines is None:
            return None
        rendered_identity = []
        identity_height = 0
        for label, wrapped, line_height, font in identity_lines:
            rendered_identity.append((f"{label}: {wrapped[0]}", line_height, font))
            rendered_identity.extend(
                (f"  {part}", line_height, font) for part in wrapped[1:]
            )
            identity_height += len(wrapped) * line_height
        net_label_y = 64 + identity_height
        net_value_y = net_label_y + 24
        # Font 3 at 2x2 occupies 48 dots; leave a four-dot safety gap.
        theoretical_y = net_value_y + 52
        bar_y = max(207, theoretical_y + 23 if values["fabricated_theoretical"] is not None else net_value_y + 52)
        contribution_label_y = bar_y + 5
        contribution_y = contribution_label_y + 18
        units_y = contribution_y + 36
        order_y = units_y + 26
        if order_y + 13 > cls.STATUS_BAND_Y:
            raise ValueError("Identidad PZ/COLOR excede la altura fisica disponible")
        return {
            "identity": rendered_identity,
            "net_label_y": net_label_y,
            "net_value_y": net_value_y,
            "theoretical_y": theoretical_y,
            "bar_y": bar_y,
            "contribution_label_y": contribution_label_y,
            "contribution_y": contribution_y,
            "units_y": units_y,
            "order_y": order_y,
        }

    @classmethod
    def _status_tspl(cls, x, title):
        # The TE200's built-in font 2 advances 12 dots and is 20 dots high.
        left = x + (cls.STICKER_WIDTH - len(title) * 12) // 2
        return [
            f'TEXT {left},{cls.STATUS_TEXT_Y},"2",0,1,1,"{title}"',
            f'TEXT {left + 1},{cls.STATUS_TEXT_Y},"2",0,1,1,"{title}"',
            f'REVERSE {x + 8},{cls.STATUS_BAND_Y},{cls.STICKER_WIDTH - 16},{cls.STATUS_BAND_HEIGHT}',
        ]

    @classmethod
    def _status_svg(cls, x, title):
        return (
            f'<rect x="{x + 8}" y="{cls.STATUS_BAND_Y}" width="{cls.STICKER_WIDTH - 16}" '
            f'height="{cls.STATUS_BAND_HEIGHT}" fill="#111"/>'
            f'<text x="{x + cls.STICKER_WIDTH // 2}" y="{cls.STATUS_TEXT_Y + 17}" '
            'font-family="monospace" font-size="20" font-weight="700" '
            f'text-anchor="middle" fill="white">{escape(title)}</text>'
        )

    def _structured_post_weight_column(self, x, payload, values, order_context, operational_datetime):
        geometry = self._structured_post_column_values(payload, values, order_context)
        contribution_text = (
            values["contribution"]
            if payload.get("source_historical_manga_id") and values["contribution"] == "-"
            else f'+{_safe(values["contribution"], 9)}'
        )
        commands = [
            f"BOX {x + 1},2,{x + self.STICKER_WIDTH - 2},398,2",
            f'TEXT {x + 8},12,"2",0,1,1,"MANGA: {_safe(payload.get("codigo_manga"), 32)}"',
            # The structured identity starts at y=64. Compact only these
            # header rows; keep their existing native font sizes and leave a
            # real four-dot gap before PZ/COLOR.
            f'TEXT {x + 8},34,"1",0,1,1,"{_safe(operational_datetime, 46)}"',
            f'TEXT {x + 8},48,"1",0,1,1,"MAQUINISTA: {_safe(payload.get("maquinista"), 31)}"',
        ]
        identity_y = 64
        for line, line_height, font in geometry["identity"]:
            commands.append(
                f'TEXT {x + 8},{identity_y},"{font}",0,1,1,"'
                f'{line.replace(chr(34), chr(39))}"'
            )
            identity_y += line_height
        commands.extend([
            f'TEXT {x + 8},{geometry["net_label_y"]},"2",0,1,1,"{values["net_label"]}"',
            f'TEXT {x + 62},{geometry["net_value_y"]},"3",0,2,2,"{_safe(values["net"], 10)}"',
        ])
        if values["fabricated_theoretical"] is not None:
            commands.append(
                f'TEXT {x + 8},{geometry["theoretical_y"]},"1",0,1,1,'
                f'"PESO FABRICADO TEORICO (kg): {_safe(values["fabricated_theoretical"], 9)}"'
            )
        commands.extend([
            f'BAR {x + 8},{geometry["bar_y"]},{self.STICKER_WIDTH - 16},2',
            f'TEXT {x + 8},{geometry["contribution_label_y"]},"1",0,1,1,"{values["contribution_label"]}"',
            f'TEXT {x + self.STICKER_WIDTH - 8 - 24 * len(contribution_text)},{geometry["contribution_y"]},"4",0,1,1,"{contribution_text}"',
        ])
        if values["shows_units"]:
            commands.append(f'TEXT {x + 8},{geometry["units_y"]},"2",0,1,1,"{values["quantity_label"]}: {_safe(values["quantity"], 10)} UN"')
        commands.append(f'TEXT {x + 8},{geometry["order_y"]},"1",0,1,1,"{_safe(order_context, 46)}"')
        commands.extend(self._status_tspl(x, values["title"]))
        return "\n".join(commands)

    def _weight_column(self, x, item, printed_at):
        payload = item["payload"]
        is_post = self._document_type(payload) == "POSTPESAJE"
        values = self._weight_values(payload)
        contribution_text = (
            values["contribution"]
            if payload.get("source_historical_manga_id") and values["contribution"] == "-"
            else "+" + _safe(values["contribution"], 9)
        )
        contribution_x = (
            x + self.STICKER_WIDTH - 8 - 24 * len(contribution_text)
            if is_post else x + 286
        )
        order_label, order_value = self._order_row(payload)
        order_context = (
            f'OT CIERRE: {payload["ot_cierre"]}'
            if payload.get("ot_cierre")
            else f"{order_label}: {order_value}"
        )
        operational_datetime = self._display_operational_datetime(
            payload, printed_at
        )
        if is_post and self._structured_post_fields(payload):
            return self._structured_post_weight_column(
                x, payload, values, order_context, operational_datetime
            )
        legacy_post_lines = (
            self._legacy_post_name_lines(payload) if is_post else ()
        )
        legacy_shift = (
            self._legacy_post_layout_shift(legacy_post_lines) if is_post else 0
        )
        commands = [
            f"BOX {x + 1},2,{x + self.STICKER_WIDTH - 2},398,2",
            f'TEXT {x + 8},12,"2",0,1,1,"MANGA: {_safe(payload.get("codigo_manga"), 32)}"',
            f'TEXT {x + 8},38,"1",0,1,1,"{_safe(operational_datetime, 46)}"',
            f'TEXT {x + 8},58,"1",0,1,1,"MAQUINISTA: {_safe(payload.get("maquinista"), 31)}"',
            *([
                f'TEXT {x + 8},{78 + index * self.LINE_HEIGHT},"1",0,1,1,"{line}"'
                for index, line in enumerate(legacy_post_lines)
            ] if is_post else []),
            f'TEXT {x + 8},{(100 + legacy_shift) if is_post else 84},"2",0,1,1,"{values["net_label"]}"',
            f'TEXT {x + 62},{(124 + legacy_shift) if is_post else 108},"3",0,2,2,"{_safe(values["net"], 10)}"',
        ]
        if values["fabricated_theoretical"] is not None:
            commands.append(
                f'TEXT {x + 8},{184 + legacy_shift},"1",0,1,1,'
                f'"PESO FABRICADO TEORICO (kg): '
                f'{_safe(values["fabricated_theoretical"], 9)}"'
            )
        detail_shift = min(legacy_shift, 20)
        commands.extend((
            f'BAR {x + 8},{207 + legacy_shift},{self.STICKER_WIDTH - 16},2',
            f'TEXT {x + 8},{246 + detail_shift},"1",0,1,1,"{values["contribution_label"]}"',
            f'TEXT {contribution_x},{(264 + detail_shift) if is_post else 244},"4",0,1,1,"{contribution_text}"',
            *([] if is_post else [f'TEXT {x + 8},276,"1",0,1,1,"{_safe(payload.get("pieza_color"), 46)}"']),
        ))
        if values["shows_units"]:
            commands.append(f'TEXT {x + 8},{300 + detail_shift},"2",0,1,1,"{values["quantity_label"]}: {_safe(values["quantity"], 10)} UN"')
        commands.append(f'TEXT {x + 8},{326 + detail_shift},"1",0,1,1,"{_safe(order_context, 46)}"')
        commands.extend(self._status_tspl(x, values["title"]))
        return "\n".join(commands)

    @staticmethod
    def _piece_name(payload):
        # Remove only the catalog-code suffix, never edit the historical payload.
        text = str(payload.get("pieza_color") or "").strip()
        sku = payload.get("pieza_color_sku") or payload.get("sku")
        if sku:
            return re.sub(r'\s*\(' + re.escape(str(sku)) + r'\)\s*$', '', text).strip()
        # Historical payloads omit a separate SKU. Restrict fallback to catalog
        # families present in SCM rather than removing arbitrary name parentheses.
        return re.sub(r'\s+\((?:PC|P|PT)-[A-Z0-9]+(?:-[A-Z0-9]+)*\)\s*$', '', text).strip()

    @classmethod
    def _legacy_post_name_lines(cls, payload):
        """Wrap a historical POST name without changing its source text.

        Legacy POST payloads do not have the structured identity contract, so
        the original ``pieza_color`` value remains the only authoritative
        display source.  The old renderer rejected values over one physical
        line; wrapping keeps every character while allowing the numeric and
        correlativo rows to move down as one block.  Four lines is the maximum
        that keeps the SVG baseline and its text extent inside the 400-dot
        physical cell.
        """
        value = str(payload.get("pieza_color") or "").strip().replace('"', "'")
        lines = textwrap.wrap(
            value,
            width=46,
            break_long_words=True,
            break_on_hyphens=False,
            replace_whitespace=False,
            drop_whitespace=False,
        ) or [""]
        cls._legacy_post_layout_shift(lines)
        return lines

    @classmethod
    def _legacy_post_layout_shift(cls, lines):
        shift = (len(lines) - 1) * cls.LINE_HEIGHT
        svg_order_y = cls.LEGACY_POST_SVG_ORDER_Y + shift
        if (
            len(lines) > cls.LEGACY_POST_NAME_MAX_LINES
            or svg_order_y + cls.LEGACY_POST_SVG_ORDER_EXTENT > cls.LABEL_HEIGHT_DOTS
        ):
            raise ValueError("Nombre historico POST excede la altura fisica disponible")
        return shift

    @staticmethod
    def _manga_number(payload):
        match = re.search(r'(?:^|-)M(\d+)$', str(payload.get("codigo_manga") or ""))
        if not match:
            raise ValueError("El codigo de manga no contiene correlativo imprimible")
        number = str(int(match.group(1)))
        scale = min(3, 119 // (12 * len(number)))
        if scale < 1:
            raise ValueError("Correlativo excede la columna fisica disponible")
        return number, scale

    @staticmethod
    def _compact_display(label, value, body):
        text = f"{label}: {_safe(value, 46)}"
        # Only descriptive names may be visually abbreviated in the narrow body.
        # Identifiers, dates and kg values must remain complete.
        if body and len(text) > 29:
            if label in {"MAQUINA", "TIPO MANGA", "OPE"}:
                return text[:26] + "..."
            raise ValueError("Campo de preetiqueta excede la columna: " + label)
        return text

    @classmethod
    def _e1_layout_kind(cls, payload):
        """Return the explicit E1 role without changing historical templates."""
        template = payload.get("template") or {}
        version = template.get("version")
        if template.get("layout") == "E1_ARIAL_NARROW_BOLD":
            return cls._document_type(payload)
        if template.get("barcode_contract") == "MANGA_CODE128":
            return cls._document_type(payload)
        return {
            "PREPESAJE_TSPL_6": "PREPESAJE",
            "CONTROL_PESO_TSPL_3": "CONTROL_PESO",
            "POSTPESAJE_TSPL_6": "POSTPESAJE",
        }.get(version)

    @classmethod
    def _e1_vertical_cuts(cls, payload):
        """Return approved blank gutters for the calibrated E1 roll profile."""
        kind = cls._e1_layout_kind(payload)
        if kind == "PREPESAJE":
            return ((258, 265), (340, 348), (378, 382))
        if kind == "CONTROL_PESO":
            return ((281, 300),)
        if kind == "POSTPESAJE":
            identity = (
                cls._structured_post_fields(payload)
                if payload.get("identidad_producto")
                else None
            )
            if identity and identity.get("VAR"):
                return ((197, 202), (294, 297), (326, 332), (354, 359))
            return ((293, 312),)
        return ()

    @staticmethod
    def _e1_graphics():
        # Lazy import keeps legacy rendering independent from the optional
        # rasterizer and lets callers provide the approved font at print time.
        import plant_label_graphics

        return plant_label_graphics

    @staticmethod
    def _e1_text(x, y, value, size=14, *, anchor="start", text_length=None, font_role="narrow", ink="#111"):
        length_attr = "" if text_length is None else f' textLength="{text_length}" lengthAdjust="spacingAndGlyphs"'
        # Grow the glyph outline before reducing to thermal dots. Small text
        # needs less expansion to preserve its counters and accent marks.
        outline = min(1.75, max(0, (size - 7) * 0.055))
        if font_role == "bold":
            family, stretch, weight = "Arial", "normal", "700"
        elif font_role == "regular":
            family, stretch, weight = "Arial", "normal", "400"
        else:
            family, stretch, weight = "Arial Narrow, Arial", "condensed", "700"
        return (
            f'<text x="{x}" y="{y}" font-family="{family}" '
            f'font-stretch="{stretch}" font-size="{size}px" '
            f'font-weight="{weight}" data-font-role="{font_role}" '
            f'text-anchor="{anchor}" fill="{ink}" stroke="{ink}" '
            f'stroke-width="{outline:.2f}" stroke-linejoin="round"{length_attr}>'
            f'{escape(str(value if value is not None else ""), quote=True)}</text>'
        )

    @staticmethod
    def _e1_line(x1, y1, x2, y2, width=2):
        return f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#111" stroke-width="{width}" />'

    @staticmethod
    def _e1_kg(value):
        if value is None:
            return ""
        return ScmPrelabelService._display_kg(value).replace(".", ",")

    @staticmethod
    def _e1_is_kg(payload):
        for key in ("unidad_medida", "unidad", "uom", "uom_name", "articulo_unidad", "unidad_articulo"):
            value = str(payload.get(key) or "").strip().upper()
            if value in {"KG", "KGS", "KILOGRAMO", "KILOGRAMOS"}:
                return True
        return False

    @classmethod
    def _e1_fit_text(cls, x, y, value, max_width, size=14, *, anchor="start", min_size=8, font_role="narrow"):
        """Fit measured E1 text inside its physical cell using its selected face."""
        text = str(value if value is not None else "")
        if not text:
            return cls._e1_text(x, y, text, size, anchor=anchor, font_role=font_role)
        # Reserve the outline on both ends when fitting to a physical cell.
        max_width -= 3
        try:
            from PIL import ImageFont
            fonts = {
                "narrow": os.environ.get("SCM_ARIAL_NARROW_BOLD") or str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "ARIALNB.TTF"),
                "bold": os.environ.get("SCM_ARIAL_BOLD") or str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "ARIALBD.TTF"),
                "regular": os.environ.get("SCM_ARIAL_REGULAR") or str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "ARIAL.TTF"),
            }
            font_path = fonts.get(font_role, fonts["narrow"])
            measured = ImageFont.truetype(font_path, size).getlength(text)
            if measured <= max_width:
                return cls._e1_text(x, y, text, size, anchor=anchor, font_role=font_role)
            fitted = max(min_size, int(size * max_width / measured))
            fitted_width = ImageFont.truetype(font_path, fitted).getlength(text)
            if fitted_width <= max_width:
                return cls._e1_text(x, y, text, fitted, anchor=anchor, font_role=font_role)
            return cls._e1_text(x, y, text, fitted, anchor=anchor, text_length=max_width, font_role=font_role)
        except (ImportError, OSError, AttributeError, ValueError):
            return cls._e1_text(x, y, text, size, anchor=anchor, font_role=font_role)

    @staticmethod
    def _e1_operational_context(payload):
        """Use the effective OT snapshot for machine and shift when present."""
        effective = payload.get("closing_ot") or payload.get("current_ot") or {}
        if not isinstance(effective, dict):
            effective = {}
        machine = effective.get("maquina_nombre_snapshot")
        if not machine:
            machine_value = effective.get("maquina")
            machine = machine_value.get("nombre") if isinstance(machine_value, dict) else machine_value
        return {
            "maquina": machine or payload.get("maquina") or "",
            "turno": effective.get("turno") or effective.get("turno_nombre") or payload.get("turno") or "",
        }

    @staticmethod
    def _e1_correlativo(payload, *, padded=False):
        value = payload.get("correlativo")
        if value is None:
            value, _ = ScmPrelabelService._manga_number(payload)
        try:
            numeric = int(str(value))
        except (TypeError, ValueError):
            return str(value)
        return f"{numeric:03d}" if padded else str(numeric)

    @classmethod
    def _e1_prelabel_svg(cls, payload, printed_at):
        code = str(payload.get("codigo_manga") or "").strip()
        if not code:
            raise ScmLabelFormatError("La preetiqueta requiere codigo_manga")
        of_value = str(payload.get("of_ot") or "").split(" - ", 1)[0].strip()
        if not of_value:
            match = re.search(r"(OF[-]?\d+)", code, re.IGNORECASE)
            of_value = match.group(1) if match else code
        if re.fullmatch(r"OF\d+", of_value, re.IGNORECASE):
            of_value = f"OF-{of_value[2:]}"
        correlativo = cls._e1_correlativo(payload)
        kg = payload.get("kg_teoricos")
        if kg is None:
            kg = payload.get("kg_estimados")
        kg_text = "" if kg is None else str(kg)
        if kg_text and not kg_text.lower().endswith("kg"):
            kg_text += " kg"
        context = cls._e1_operational_context(payload)
        rows = [
            ("MÁQUINA", context["maquina"]),
            ("TIPO MANGA", payload.get("tipo_manga")),
            ("TURNO", context["turno"]),
            ("F. OT ORIG.", payload.get("fecha_ot_origen") or payload.get("fecha_ot")),
            ("OPE", payload.get("operador") or payload.get("maquinista")),
            ("IMP", printed_at),
            ("KG TEÓRICOS", kg_text),
        ]
        if payload.get("op"):
            rows.insert(0, ("OP", payload["op"]))
        parts = [
            '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="400" viewBox="0 0 400 400">',
            '<rect x="2" y="10" width="396" height="380" fill="white" stroke="#111" stroke-width="2" />',
            cls._e1_line(2, 99, 398, 99), cls._e1_line(2, 245, 398, 245),
            cls._e1_line(260, 99, 260, 245),
            cls._e1_fit_text(200, 47, of_value, 245, 43, anchor="middle", font_role="bold"),
            cls._e1_fit_text(16, 71, f"PZA: {payload.get('pieza') or payload.get('pieza_color') or ''}", 377, 19),
            cls._e1_fit_text(16, 92, f"COLOR: {payload.get('color') or ''}", 377, 19),
        ]
        y = 119 if not payload.get("op") else 114
        step = 17 if payload.get("op") else 19
        row_size = 17 if payload.get("op") else 19
        for label, value in rows:
            parts.append(cls._e1_fit_text(16, y, f"{label}: {'' if value is None else value}", 236, row_size))
            y += step
        number = str(correlativo)
        parts.append(cls._e1_fit_text(326, 207, number, 115, 96, anchor="middle", font_role="bold", min_size=8))
        for left, top, width, height in _code128_b_bars(code):
            parts.append(f'<rect x="{left}" y="{top}" width="{width}" height="{height}" fill="#111" data-role="barcode" />')
        parts.append(cls._e1_fit_text(200, 369, code, 370, 22, anchor="middle", font_role="bold"))
        parts.append("</svg>")
        return "".join(parts)

    @classmethod
    def _e1_header(cls, payload):
        code = str(payload.get("codigo_manga") or "")
        context = cls._e1_operational_context(payload)
        number = cls._e1_correlativo(payload, padded=True)
        return [
            '<rect x="2" y="10" width="396" height="380" fill="white" stroke="#111" stroke-width="2" />',
            cls._e1_line(2, 82, 398, 82), cls._e1_line(134, 10, 134, 82), cls._e1_line(282, 10, 282, 82),
            cls._e1_line(2, 113, 398, 113), cls._e1_text(70, 25, "MÁQUINA", 14, anchor="middle", font_role="bold"),
            cls._e1_text(208, 25, "FECHA Y TURNO", 14, anchor="middle", font_role="bold"), cls._e1_text(337, 25, "MANGA", 14, anchor="middle", font_role="bold"),
            cls._e1_fit_text(70, 65, context["maquina"], 120, 25, anchor="middle", font_role="bold"),
            cls._e1_fit_text(208, 48, payload.get("fecha_ot"), 140, 20, anchor="middle", font_role="bold"),
            cls._e1_fit_text(208, 70, context["turno"], 140, 20, anchor="middle", font_role="bold"),
            cls._e1_text(337, 66, number, 36, anchor="middle", font_role="bold"),
            cls._e1_text(16, 104, "ID DE MANGA", 14), cls._e1_fit_text(122, 104, code, 265, 19, font_role="bold"),
        ]

    @classmethod
    def _e1_footer(cls, title):
        return [
            '<rect x="1" y="361" width="398" height="30" fill="#111" data-role="footer" />',
            cls._e1_text(200, 382, title, 18, anchor="middle", font_role="bold", ink="white"),
        ]

    @staticmethod
    def _e1_weighing_stamp(payload):
        raw = payload.get("pesada_at")
        if not isinstance(raw, str) or not raw:
            return "—"
        try:
            instant = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return "—"
        if instant.tzinfo is None:
            return "—"
        return instant.astimezone(_station_timezone("America/Lima")).strftime("%d/%m/%Y - %H:%M")

    @classmethod
    def _e1_weight_svg(cls, payload, kind):
        values = cls._weight_values(payload)
        is_control = kind == "CONTROL_PESO"
        identity = cls._structured_post_fields(payload) if not is_control and payload.get("identidad_producto") else None
        piece = (identity or {}).get("PZ") or payload.get("pieza") or cls._piece_name(payload) or ""
        color = (identity or {}).get("COLOR") or payload.get("color") or ""
        variant = (identity or {}).get("VAR")
        if not variant and payload.get("historical_description"):
            piece = payload["historical_description"]
        net_rule = 247 if variant else 234
        net_label_y = 227 if variant else 214
        net_value_y = 236 if variant else 223
        details = (266, 288, 311) if variant else (257, 285, 313)
        net_label = "PESO NETO REAL" if is_control else "PESO NETO"
        contribution_label = "Aporte desde el control anterior" if is_control else "Aporte del último tramo"
        contribution = values["contribution"]
        contribution_text = "-" if contribution in (None, "") else f"+{cls._e1_kg(contribution)} kg"
        parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="400" height="400" viewBox="0 0 400 400">']
        parts.extend(cls._e1_header(payload))
        product_bottom = 193 if variant else 189
        color_baseline = 168 if variant else 182
        parts.extend([cls._e1_line(2, product_bottom, 398, product_bottom),
                      cls._e1_line(2, net_rule, 398, net_rule), cls._e1_line(2, 322, 398, 322),
                      cls._e1_text(16, 126 if variant else 127, "PIEZA", 12 if variant else 14, font_role="bold"), cls._e1_fit_text(16, 145 if variant else 153, piece, 377, 21 if variant else 26, font_role="bold"),
                      cls._e1_text(16, color_baseline, "COLOR", 14, font_role="bold"), cls._e1_fit_text(83, color_baseline, color, 301, 20 if variant else 25, font_role="bold"),
                      cls._e1_text(16, net_label_y, net_label, 17, font_role="bold"), cls._e1_fit_text(384, net_value_y, f"{cls._e1_kg(values['net'])} kg", 205, 40, anchor="end", font_role="bold"),
                      cls._e1_text(16, details[0], contribution_label, 14, font_role="regular"), cls._e1_text(384, details[0], contribution_text, 16, anchor="end", font_role="bold")])
        if not is_control and values["fabricated_theoretical"] is not None:
            parts.append(cls._e1_text(16, details[1], "Peso fabricado teórico", 14, font_role="regular"))
            parts.append(cls._e1_text(384, details[1], f"{cls._e1_kg(values['fabricated_theoretical'])} kg", 15, anchor="end", font_role="bold"))
        if variant:
            parts.extend([cls._e1_text(16, 184, "VARIANTE", 13, font_role="bold"), cls._e1_fit_text(99, 184, variant, 285, 16, font_role="bold")])
        show_units = (not is_control and values["quantity"] is not None and not cls._e1_is_kg(payload))
        if show_units:
            parts.extend([cls._e1_text(16, details[2], values["quantity_label"], 14, font_role="regular"), cls._e1_text(384, details[2], f"{values['quantity']} un.", 15, anchor="end", font_role="bold")])
        parts.extend([
            cls._e1_fit_text(16, 350, payload.get("maquinista") or "", 225, 16, font_role="regular"),
            cls._e1_text(384, 350, cls._e1_weighing_stamp(payload), 16, anchor="end", font_role="regular"),
        ])
        parts.extend(cls._e1_footer("MANGA ABIERTA" if is_control else "MANGA CERRADA"))
        parts.append("</svg>")
        return "".join(parts)

    @classmethod
    def _e1_svg(cls, payload, kind, printed_at):
        if kind == "PREPESAJE":
            return cls._e1_prelabel_svg(payload, printed_at)
        return cls._e1_weight_svg(payload, kind)

    def _e1_tspl_column(self, x, item, printed_at):
        payload = item["payload"]
        svg = self._e1_svg(payload, self._e1_layout_kind(payload), printed_at)
        graphics = self._e1_graphics()
        cuts = self._e1_vertical_cuts(payload)
        try:
            return graphics.svg_commands(svg, x, cuts=cuts)
        except TypeError as exc:
            # Test doubles and older isolated preview clients expose the
            # original two-argument hook; production graphics always accepts
            # the calibrated compression keyword.
            if "unexpected keyword argument 'cuts'" not in str(exc):
                raise
            return graphics.svg_commands(svg, x)

    def _e1_preview_column(self, x, item, printed_at):
        payload = item["payload"]
        svg = self._e1_svg(payload, self._e1_layout_kind(payload), printed_at)
        graphics = self._e1_graphics()
        cuts = self._e1_vertical_cuts(payload)
        try:
            preview = graphics.svg_preview(svg, cuts=cuts)
        except TypeError as exc:
            if "unexpected keyword argument 'cuts'" not in str(exc):
                raise
            preview = graphics.svg_preview(svg)
        return f'<g transform="translate({x},0)">{preview}</g>'

    def _column(self, x, item, printed_at):
        payload = item["payload"]
        if self._e1_layout_kind(payload):
            return self._e1_tspl_column(x, item, printed_at)
        if not self._requires_qr(payload):
            return self._weight_column(x, item, printed_at)
        if self._uses_compact_layout(payload):
            return self._compact_prelabel_column(x, item, printed_at)
        qr = self._qr_text(payload)
        y = self.TEXT_START_Y
        commands = [
            f"BAR {x},{self.TOP_BAR_Y},{self.STICKER_WIDTH},3"
        ]
        rows = self._rows(payload, printed_at)
        for label, value in rows:
            commands.append(
                f'TEXT {x + 5},{y},"1",0,1,1,'
                f'"{label}: {_safe(value)}"'
            )
            y += self.LINE_HEIGHT
        commands.append(f"BAR {x},{y},{self.STICKER_WIDTH},2")
        qr_y = y + self.QR_GAP_Y
        qr_size = self._qr_code(payload).modules_count * self.QR_MODULE_DOTS
        if qr_y + qr_size > self.LABEL_HEIGHT_DOTS:
            raise ValueError(
                "El QR SCM excede la altura fisica disponible de la etiqueta"
            )
        commands.append(
            f'QRCODE {x + 120},{qr_y},L,'
            f'{self.QR_MODULE_DOTS},A,0,'
            f'"{_tspl_quoted(qr)}"'
        )
        return "\n".join(commands)

    def _compact_prelabel_column(self, x, item, printed_at):
        payload = item["payload"]
        qr_text = self._qr_text(payload)
        qr_size = self._qr_code(payload).modules_count * self.QR_MODULE_DOTS
        qr_x = x + (self.STICKER_WIDTH - qr_size) // 2
        general_points = self._dots_to_tspl_points(
            self.COMPACT_GENERAL_DOTS
        )
        if self.COMPACT_QR_Y + qr_size > self.LABEL_HEIGHT_DOTS:
            raise ValueError(
                "El QR SCM excede la altura fisica disponible de la etiqueta"
            )
        commands = [
            f"BOX {x + 1},2,{x + self.STICKER_WIDTH - 2},398,2",
            (
                f'TEXT {x + 7},10,"0",0,{general_points},'
                f'{general_points},"MANGA:"'
            ),
            (
                f'TEXT {x + self.COMPACT_MANGA_CODE_X},12,"2",0,1,1,'
                f'"{_safe(payload.get("codigo_manga"), 24)}"'
            ),
        ]
        y = self.COMPACT_ROW_START_Y
        body = False
        for label, value in self._compact_rows(payload, printed_at):
            if label is None:
                commands.append(
                    f"BAR {x + 7},{y},{self.STICKER_WIDTH - 16},2"
                )
                y += 5
                body = True
                continue
            commands.append(
                f'TEXT {x + 7},{y},"0",0,{general_points},'
                f'{general_points},'
                f'"{self._compact_display(label, value, body)}"'
            )
            y += self.COMPACT_LINE_HEIGHT
        number, scale = self._manga_number(payload)
        number_x = x + 272 + (119 - len(number) * 12 * scale) // 2
        commands.extend((
            f'BAR {x + 260},79,1,{self.COMPACT_SEPARATOR_Y - 79}',
            f'TEXT {number_x},87,"2",0,{scale},6,"{number}"',
        ))
        commands.extend((
            f"BAR {x + 1},{self.COMPACT_SEPARATOR_Y},"
            f"{self.STICKER_WIDTH - 3},2",
            (
                f'QRCODE {qr_x},{self.COMPACT_QR_Y},L,'
                f'{self.QR_MODULE_DOTS},A,0,'
                f'"{_tspl_quoted(qr_text)}"'
            ),
        ))
        return "\n".join(commands)

    @classmethod
    def _qr_data_uri(cls, payload):
        qr = cls._qr_code(payload)
        image = qr.make_image(fill_color="black", back_color="white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return (
            "data:image/png;base64," + base64.b64encode(
                buffer.getvalue()
            ).decode("ascii"),
            qr.modules_count * cls.QR_MODULE_DOTS,
        )

    def _svg_column(self, x, item, printed_at):
        payload = item["payload"]
        if self._e1_layout_kind(payload):
            return self._e1_preview_column(x, item, printed_at)
        if not self._requires_qr(payload):
            return self._svg_weight_column(x, item, printed_at)
        if self._uses_compact_layout(payload):
            return self._svg_compact_prelabel_column(x, item, printed_at)
        rows = self._rows(payload, printed_at)
        y = self.TEXT_START_Y + 11
        parts = [
            f'<rect x="{x}" y="18" width="{self.STICKER_WIDTH}" '
            f'height="{self.LABEL_HEIGHT_DOTS - 18}" rx="4" '
            'fill="white" stroke="#111" stroke-width="2"/>',
        ]
        for label, value in rows:
            parts.append(
                f'<text x="{x + 7}" y="{y}" font-family="Arial, sans-serif" '
                f'font-size="13" font-weight="600">'
                f'{escape(f"{label}: {_safe(value)}")}</text>'
            )
            y += self.LINE_HEIGHT
        separator_y = self.TEXT_START_Y + len(rows) * self.LINE_HEIGHT
        qr_data_uri, qr_size = self._qr_data_uri(payload)
        parts.extend((
            f'<line x1="{x}" y1="{separator_y}" '
            f'x2="{x + self.STICKER_WIDTH}" y2="{separator_y}" '
            'stroke="#111" stroke-width="2"/>',
            f'<image href="{qr_data_uri}" x="{x + 120}" '
            f'y="{separator_y + self.QR_GAP_Y}" '
            f'width="{qr_size}" height="{qr_size}"/>',
        ))
        return "".join(parts)

    def _svg_compact_prelabel_column(self, x, item, printed_at):
        payload = item["payload"]
        qr_data_uri, qr_size = self._qr_data_uri(payload)
        qr_x = x + (self.STICKER_WIDTH - qr_size) // 2
        parts = [
            f'<rect x="{x + 1}" y="2" width="{self.STICKER_WIDTH - 3}" '
            f'height="396" rx="4" fill="white" stroke="#111" '
            'stroke-width="2"/>',
            f'<text x="{x + 7}" y="29" font-family="Arial, sans-serif" '
            f'font-size="{self.COMPACT_GENERAL_DOTS}" font-weight="700">'
            'MANGA:</text>',
            (
                f'<text x="{x + self.COMPACT_MANGA_CODE_X}" y="31" '
                'font-family="Courier New, monospace" '
                f'font-size="{self.COMPACT_MANGA_DOTS}" font-weight="900">'
                f'{escape(_safe(payload.get("codigo_manga"), 24))}</text>'
            ),
        ]
        y = 54
        body = False
        for label, value in self._compact_rows(payload, printed_at):
            if label is None:
                separator_y = y - 14
                parts.append(
                    f'<line x1="{x + 7}" y1="{separator_y}" '
                    f'x2="{x + self.STICKER_WIDTH - 9}" '
                    f'y2="{separator_y}" stroke="#111" stroke-width="2"/>'
                )
                y += 5
                body = True
                continue
            parts.append(
                f'<text x="{x + 7}" y="{y}" '
                'font-family="Arial, sans-serif" '
                f'font-size="{self.COMPACT_GENERAL_DOTS}" font-weight="700">'
                f'{escape(self._compact_display(label, value, body))}</text>'
            )
            y += self.COMPACT_LINE_HEIGHT
        number, scale = self._manga_number(payload)
        number_x = x + 272 + (119 - len(number) * 12 * scale) // 2
        parts.extend((
            f'<path d="M{x + 260} 79V{self.COMPACT_SEPARATOR_Y}" stroke="#111"/>',
            f'<text x="{number_x}" y="199" font-family="monospace" '
            f'font-size="120" textLength="{len(number) * 12 * scale}" '
            f'lengthAdjust="spacingAndGlyphs">{number}</text>',
        ))
        parts.extend((
            f'<line x1="{x + 1}" y1="{self.COMPACT_SEPARATOR_Y}" '
            f'x2="{x + self.STICKER_WIDTH - 2}" '
            f'y2="{self.COMPACT_SEPARATOR_Y}" stroke="#111" '
            'stroke-width="2"/>',
            f'<image href="{qr_data_uri}" x="{qr_x}" '
            f'y="{self.COMPACT_QR_Y}" width="{qr_size}" '
            f'height="{qr_size}"/>',
        ))
        return "".join(parts)

    def _svg_structured_post_weight_column(self, x, payload, values, order_context, operational_datetime):
        geometry = self._structured_post_column_values(payload, values, order_context)
        contribution_text = (
            values["contribution"]
            if payload.get("source_historical_manga_id") and values["contribution"] == "-"
            else f'+{values["contribution"]}'
        )
        text = lambda y, value, size=15, weight=600, anchor="start", x_pos=None: (
            f'<text x="{x_pos if x_pos is not None else x + 8}" y="{y}" '
            f'font-family="Arial, sans-serif" font-size="{size}" '
            f'font-weight="{weight}" text-anchor="{anchor}">'
            f'{escape(str(value or ""))}</text>'
        )
        parts = [
            f'<rect x="{x + 1}" y="2" width="{self.STICKER_WIDTH - 3}" height="396" '
            'rx="4" fill="white" stroke="#111" stroke-width="3"/>',
            text(28, f'MANGA: {_safe(payload.get("codigo_manga"), 32)}', 20, 800),
            text(46, operational_datetime, 12, 600),
            text(60, f'MAQUINISTA: {_safe(payload.get("maquinista"), 31)}', 12, 700),
        ]
        identity_y = 64
        for line, line_height, font in geometry["identity"]:
            parts.append(
                text(
                    identity_y + (20 if font == 2 else 12),
                    line,
                    20 if font == 2 else 12,
                    700,
                )
            )
            identity_y += line_height
        parts.extend([
            text(geometry["net_label_y"] + 18, values["net_label"], 20, 800),
            text(geometry["net_value_y"] + 48, values["net"], 48, 900, "middle", x + 200),
        ])
        if values["fabricated_theoretical"] is not None:
            parts.append(text(
                geometry["theoretical_y"] + 14,
                f'PESO FABRICADO TEORICO (kg): {values["fabricated_theoretical"]}',
                13,
                700,
            ))
        parts.extend([
            f'<line x1="{x + 8}" y1="{geometry["bar_y"]}" '
            f'x2="{x + 392}" y2="{geometry["bar_y"]}" stroke="#111" stroke-width="2"/>',
            text(geometry["contribution_label_y"] + 12, values["contribution_label"], 13, 700),
            text(geometry["contribution_y"] + 30, contribution_text, 32, 900, "end", x + 392),
        ])
        if values["shows_units"]:
            parts.append(text(geometry["units_y"] + 16, f'{values["quantity_label"]}: {values["quantity"]} UN', 17, 800))
        parts.append(text(geometry["order_y"] + 11, order_context, 12, 600))
        parts.append(self._status_svg(x, values["title"]))
        return "".join(parts)

    def _svg_weight_column(self, x, item, printed_at):
        payload = item["payload"]
        is_post = self._document_type(payload) == "POSTPESAJE"
        values = self._weight_values(payload)
        order_label, order_value = self._order_row(payload)
        order_context = (
            f'OT CIERRE: {payload["ot_cierre"]}'
            if payload.get("ot_cierre")
            else f"{order_label}: {order_value}"
        )
        operational_datetime = self._display_operational_datetime(
            payload, printed_at
        )
        if is_post and self._structured_post_fields(payload):
            return self._svg_structured_post_weight_column(
                x, payload, values, order_context, operational_datetime
            )
        legacy_post_lines = (
            self._legacy_post_name_lines(payload) if is_post else ()
        )
        legacy_shift = (
            self._legacy_post_layout_shift(legacy_post_lines) if is_post else 0
        )
        contribution_text = (
            values["contribution"]
            if payload.get("source_historical_manga_id") and values["contribution"] == "-"
            else f'+{values["contribution"]}'
        )
        text = lambda y, value, size=15, weight=600, anchor="start", x_pos=None: (
            f'<text x="{x_pos if x_pos is not None else x + 8}" y="{y}" '
            f'font-family="Arial, sans-serif" font-size="{size}" '
            f'font-weight="{weight}" text-anchor="{anchor}">'
            f'{escape(str(value or ""))}</text>'
        )
        parts = [
            f'<rect x="{x + 1}" y="2" width="{self.STICKER_WIDTH - 3}" '
            f'height="396" rx="4" '
            'fill="white" stroke="#111" stroke-width="3"/>',
            (
                f'<text x="{x + 8}" y="28" '
                'font-family="Courier New, monospace" font-size="20" '
                f'font-weight="800">MANGA: '
                f'{escape(_safe(payload.get("codigo_manga"), 32))}</text>'
            ),
            text(50, operational_datetime, 12, 600),
            text(70, f'MAQUINISTA: {_safe(payload.get("maquinista"), 31)}', 12, 700),
            *([
                text(90 + index * self.LINE_HEIGHT, line, 12, 600)
                for index, line in enumerate(legacy_post_lines)
            ] if is_post else []),
            text((118 + legacy_shift) if is_post else 98, values["net_label"], 18, 800),
            text((178 + legacy_shift) if is_post else 174, values["net"], 48, 900, "middle", x + 200),
        ]
        if values["fabricated_theoretical"] is not None:
            parts.append(text(
                198 + legacy_shift,
                f'PESO FABRICADO TEÓRICO (kg): {values["fabricated_theoretical"]}',
                13,
                700,
            ))
        detail_shift = min(legacy_shift, 20)
        parts.extend([
            f'<line x1="{x + 8}" y1="{207 + legacy_shift}" x2="{x + 392}" y2="{207 + legacy_shift}" '
            'stroke="#111" stroke-width="2"/>',
            text(254 + detail_shift, values["contribution_label"], 13, 700),
            text((294 + detail_shift) if is_post else 270, contribution_text, 32, 900, "end", x + 392),
            *([] if is_post else [text(289, _safe(payload.get("pieza_color"), 46), 13, 600)]),
        ])
        if values["shows_units"]:
            parts.append(text(313 + detail_shift, f'{values["quantity_label"]}: {values["quantity"]} UN', 17, 800))
        parts.append(text(337 + detail_shift, order_context, 12, 600))
        parts.append(self._status_svg(x, values["title"]))
        return "".join(parts)

    def _sheets(self, labels):
        if not 1 <= len(labels) <= 2:
            raise ValueError("El trabajo debe contener una o dos etiquetas")
        pre_flags = [self._requires_qr(item["payload"]) for item in labels]
        if any(pre_flags) and not all(pre_flags):
            raise ValueError("No mezclar PREPESAJE con comprobantes de pesaje en una fila")
        if all(pre_flags):
            identities = [item["payload"].get("codigo_manga") for item in labels]
            label_ids = [self._qr_text(item["payload"]) for item in labels]
            if len(set(identities)) != len(labels) or len(set(label_ids)) != len(labels):
                raise ValueError("La fila PREPESAJE requiere mangas y etiquetas diferentes")
            return [labels]
        # Existing original weighing/control emission is outside the PRE pairing change.
        # Formal POST copies use PostReprintRenderer's exact requested copy count.
        return [[label, label] for label in labels]

    def generate_preview_svg(self, job, *, printed_at=None):
        """Render web-preview from the same coordinates as the TSPL."""
        labels = job.get("labels") or []
        physical_sheets = self._sheets(labels)
        actual_printed_at = printed_at or datetime.now(timezone.utc)
        timezone_name = (
            current_app.config.get("TIMEZONE", "America/Lima")
            if has_app_context() else "America/Lima"
        )
        local_printed_at = actual_printed_at.astimezone(
            _station_timezone(timezone_name)
        ).strftime("%d/%m/%Y %H:%M")
        physical_e1 = any(
            self._e1_layout_kind(item["payload"])
            for item in labels
        )
        sheet_width = self.E1_PHYSICAL_WIDTH if physical_e1 else 872
        sheet_height = self.E1_PHYSICAL_HEIGHT if physical_e1 else 400
        sheets = []
        for index, row in enumerate(physical_sheets):
            content = (
                f'<rect width="{sheet_width}" height="{sheet_height}" fill="#e9edf2"/>'
                + ''.join(self._svg_column(x, label, local_printed_at)
                          for x, label in zip((self.LEFT_X, self.RIGHT_X), row))
            )
            sheets.append(
                f'<g transform="translate(0,{index * sheet_height})">'
                f'{content}</g>'
            )
        total_height = sheet_height * len(physical_sheets)
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" '
            f'viewBox="0 0 {sheet_width} {total_height}" '
            + (
                f'width="{sheet_width}px" height="{total_height}px" '
                if physical_e1 else
                f'width="109mm" height="{50 * len(physical_sheets)}mm" '
            )
            + 'role="img" aria-label="Vista previa física de etiquetas">'
            + "".join(sheets)
            + "</svg>"
        )

    def generate_tspl(self, job, *, printed_at=None):
        labels = job.get("labels") or []
        physical_sheets = self._sheets(labels)
        actual_printed_at = printed_at or datetime.now(timezone.utc)
        timezone_name = (
            current_app.config.get("TIMEZONE", "America/Lima")
            if has_app_context() else "America/Lima"
        )
        local_printed_at = actual_printed_at.astimezone(
            _station_timezone(timezone_name)
        ).strftime("%d/%m/%Y %H:%M")
        physical_e1 = any(
            self._e1_layout_kind(item["payload"])
            for item in labels
        )
        pages = []
        for row in physical_sheets:
            pages.append("CLS")
            pages.extend(self._column(x, label, local_printed_at)
                         for x, label in zip((self.LEFT_X, self.RIGHT_X), row))
            pages.append("PRINT 1,1")
        header = (
            [
                f"SIZE {self.E1_PHYSICAL_WIDTH} dot,{self.E1_PHYSICAL_HEIGHT} dot",
                f"GAP {self.E1_PHYSICAL_GAP} dot,0 dot",
                "DIRECTION 1",
                "REFERENCE 0,0",
            ] if physical_e1 else [
                "SIZE 109 mm, 50 mm",
                "GAP 3 mm, 0 mm",
                "SET REFERENCE 0,0",
                "DIRECTION 1",
            ]
        )
        return "\n".join((*header,
            "SET TEAR ON",
            "OFFSET 0 mm",
            "CODEPAGE UTF-8",
            *pages,
        )) + "\r\n"

    def print_job(
        self,
        print_job_id,
        *,
        operation_id=None,
        capture_id=None,
        manga_id=None,
    ):
        client = self.client or self._central_client()
        # Preview is deliberately read-only. The reservation happens here,
        # immediately before the irreversible interaction with the printer.
        job = client.claim_scm_print_job(
            self._station_id(), print_job_id
        )
        attempted_at = datetime.now(timezone.utc)
        try:
            tspl = self.generate_tspl(job, printed_at=attempted_at)
            preview_svg = self.generate_preview_svg(job, printed_at=attempted_at)
        except (ValueError, KeyError, TypeError) as exc:
            # Keep this boundary limited to rendering. Errors after this point
            # may follow a physical write and must not be reported as a safe
            # format failure or retried automatically.
            raise ScmLabelFormatError(str(exc)) from exc
        rendered_payload_hash = hashlib.sha256(
            tspl.encode("utf-8")
        ).hexdigest()
        printer = self.printer or current_app.config.get(
            "SCM_PRELABEL_PRINTER"
        ) or get_printer_service()
        printer_name = getattr(printer, "printer_name", None)
        try:
            success = bool(printer.print_tspl(tspl))
            state = "IMPRESA" if success else "FALLIDA_SIN_EMISION"
            error = None if success else "La impresora rechazo el trabajo"
        except Exception as exc:
            state = "EMISION_INCIERTA"
            error = str(exc)[:500]

        completed = datetime.now(timezone.utc)
        results = []
        for label in job["labels"]:
            payload = label["payload"]
            qr_payload = payload.get("qr") or {}
            attempt = ScmLabelPrintAttempt(
                print_job_id=job["print_job_id"],
                label_id=label["public_id"],
                label_type=(
                    payload.get("document_type")
                    or qr_payload.get("label_type")
                    or label.get("tipo")
                ),
                operation_id=operation_id,
                capture_id=capture_id,
                manga_id=(
                    manga_id
                    or payload.get("manga_id")
                    or qr_payload.get("manga_id")
                ),
                payload_hash=label["payload_hash"],
                rendered_payload_hash=rendered_payload_hash,
                attempted_at_utc=attempted_at,
                completed_at_utc=completed,
                printer_name=printer_name,
                result=state,
                error_detail=error,
            )
            db.session.add(attempt)
            results.append({
                "label_id": label["public_id"],
                "estado": state,
                "printer_name": printer_name,
                "error": error,
            })
        db.session.commit()
        acknowledgement = client.acknowledge_scm_print_job(
            self._station_id(),
            job["print_job_id"],
            {"results": results},
        )
        return {
            "print_job": job,
            "tspl": tspl,
            "result": state,
            "central_ack": acknowledgement,
            "preview_svg": preview_svg,
        }


def get_scm_prelabel_service():
    configured = current_app.config.get("SCM_PRELABEL_SERVICE")
    return configured or ScmPrelabelService()
