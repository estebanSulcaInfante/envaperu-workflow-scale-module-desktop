"""Render TSPL/SVG para stickers de la estación 2.

El soporte de la TSC mide 109 x 50 mm: contiene dos stickers de 50 x 50 mm
en una sola fila. Cada copia repite *la misma* identidad/medición; no se
generan dos identidades ni dos trabajos de impresión.
"""

import re
import textwrap
from xml.etree import ElementTree as ET

import qrcode
from qr_contract import QrContractError, qr_value_for


MEDIA = "50x50"
PAPER_WIDTH_DOTS = 872  # 109 mm a 203 dpi
LABEL_WIDTH_DOTS = 400  # 50 mm a 203 dpi
LABEL_HEIGHT_DOTS = 400
LABEL_ORIGINS = (24, 464)  # 3 mm de margen y separación de 5 mm
FRAME_LEFT = 1
FRAME_TOP = 2
FRAME_RIGHT = 398
FRAME_BOTTOM = 398
FRAME_DASH_DOTS = 16  # aprox. 2 mm a 203 dpi
FRAME_GAP_DOTS = 8  # aprox. 1 mm a 203 dpi
FRAME_STROKE_DOTS = 2

# Code 128-B patterns (same table used by the 25/11 gallery sample).
_CODE128_B_PATTERNS = [
    '212222','222122','222221','121223','121322','131222','122213','122312','132212','221213','221312','231212','112232','122132','122231','113222','123122','123221','223211','221132','221231','213212','223112','312131','311222','321122','321221','312212','322112','322211','212123','212321','232121','111323','131123','131321','112313','132113','132311','211313','231113','231311','112133','112331','132131','113123','113321','133121','313121','211331','231131','213113','213311','213131','311123','311321','331121','312113','312311','332111','314111','221411','431111','111224','111422','121124','121421','141122','141221','112214','112412','122114','122411','142112','142211','241211','221114','413111','241112','134111','111242','121142','121241','114212','124112','124211','411212','421112','421211','212141','214121','412121','111143','111341','131141','114113','114311','411113','411311','113141','114131','311141','411131','211412','211214','211232','2331112',
]


def _code128_b_bars(value, origin, y=250, height=64):
    data = [ord(char) - 32 for char in str(value)]
    if any(code < 0 or code > 95 for code in data):
        raise ValueError("Code 128-B no soporta el código de manga")
    checksum = (104 + sum(code * (index + 1) for index, code in enumerate(data))) % 103
    symbols = [_CODE128_B_PATTERNS[index] for index in [104, *data, checksum, 106]]
    one_dot_width = sum(sum(int(digit) for digit in symbol) for symbol in symbols)
    module = 2 if one_dot_width * 2 + 20 <= LABEL_WIDTH_DOTS else 1
    total_width = one_dot_width * module
    cursor = origin + (LABEL_WIDTH_DOTS - total_width) // 2
    bars = []
    for symbol in symbols:
        for index, digit in enumerate(symbol):
            width = int(digit) * module
            if index % 2 == 0:
                bars.append((cursor, y, width, height))
            cursor += width
    return bars


def _tspl_quoted(value):
    return (
        str(value or "")
        .replace("\\", "\\\\")
        # QRCODE data uses TSC's bracket escape for embedded double quotes.
        .replace('"', '\\[\"]')
    )


def _safe_text(value):
    return " ".join(str(value).split()).replace('"', "'")


def _frame_segments(origin):
    """Return the dashed frame as filled BAR/rect segments.

    The extents intentionally match Station 1's native BOX reference. Keeping
    one segment list for TSPL and SVG prevents the preview from drifting from
    the physical label.
    """
    left, right = origin + FRAME_LEFT, origin + FRAME_RIGHT
    top, bottom = FRAME_TOP, FRAME_BOTTOM
    horizontal_length = right - left
    vertical_length = bottom - top
    step = FRAME_DASH_DOTS + FRAME_GAP_DOTS
    segments = []
    for offset in range(0, horizontal_length, step):
        dash = min(FRAME_DASH_DOTS, horizontal_length - offset)
        segments.extend((
            (left + offset, top, dash, FRAME_STROKE_DOTS),
            (left + offset, bottom - FRAME_STROKE_DOTS + 1, dash, FRAME_STROKE_DOTS),
        ))
    for offset in range(0, vertical_length, step):
        dash = min(FRAME_DASH_DOTS, vertical_length - offset)
        segments.extend((
            (left, top + offset, FRAME_STROKE_DOTS, dash),
            (right - FRAME_STROKE_DOTS + 1, top + offset, FRAME_STROKE_DOTS, dash),
        ))
    return segments


def _separator_segments(origin):
    """Return one interior dashed rule separating identity from details."""
    left, right = origin + 10, origin + LABEL_WIDTH_DOTS - 10
    step = FRAME_DASH_DOTS + FRAME_GAP_DOTS
    return [
        (left + offset, 68, min(FRAME_DASH_DOTS, right - left - offset), FRAME_STROKE_DOTS)
        for offset in range(0, right - left, step)
    ]


def _is_union(unit):
    """Identify the UNION-* identity code used by the pilot and Central."""
    return unit.get("es_union") is True or str(unit.get("codigo") or "").upper().startswith("UNION-")


def render_sticker(unit, kind, media, output, *, strict_qr=False):
    """Renderiza una identidad en 2up horizontal.

    ``identidad`` imprime solo la identidad, ``pesaje``/``repesaje`` imprimen bruto/tara/neto
    de inventario y ``retorno`` imprime la medición neta de un retorno. El
    retorno no inventa bruto ni tara, que no existen en ese flujo.
    """
    if kind not in {"identidad", "pesaje", "repesaje", "retorno"} or media != MEDIA or output not in {"svg", "tspl"}:
        raise ValueError("Formato de etiqueta desconocido")
    code = unit.get("codigo", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,48}", code):
        raise ValueError("Código de manga inválido")
    if kind in {"pesaje", "repesaje"} and any(unit.get(k) is None for k in ("bruto", "tara", "neto")):
        raise ValueError("Primero registre el pesaje")
    if kind == "retorno" and unit.get("neto") is None:
        raise ValueError("Primero registre el retorno")

    qr_value = None
    if kind != "repesaje":
        try:
            qr_value = qr_value_for(
                label_id=unit.get("label_id"),
                qr_value=unit.get("qr_value"),
                local_scope=None if strict_qr else "mesa-inventory",
                code=code,
            )
        except (QrContractError, ValueError) as error:
            raise ValueError(str(error)) from error

    two_up = kind != "identidad"
    preview_width = PAPER_WIDTH_DOTS if two_up else LABEL_WIDTH_DOTS
    preview_viewbox = f"0 0 {PAPER_WIDTH_DOTS} {LABEL_HEIGHT_DOTS}" if two_up else "24 0 400 400"
    svg = ET.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="109mm" if two_up else "50mm",
        height="50mm",
        viewBox=preview_viewbox,
    )
    ET.SubElement(svg, "rect", x="0", y="0", width=str(preview_width), height=str(LABEL_HEIGHT_DOTS), fill="white")
    job = [
        "SIZE 109 mm, 50 mm",
        "GAP 3 mm, 0 mm",
        "DIRECTION 1",
        "REFERENCE 0,0",
        "SET TEAR ON",
        "OFFSET 0 mm",
        "CODEPAGE UTF-8",
        "CLS",
    ]

    def render_copy(origin):
        margin = origin + 34
        ink = LABEL_WIDTH_DOTS - 68
        svg_group = ET.SubElement(svg, "g", transform=f"translate({origin},0)")
        for x, frame_y, width, height in _frame_segments(origin):
            job.append(f"BAR {x},{frame_y},{width},{height}")
            ET.SubElement(
                svg_group,
                "rect",
                x=str(x - origin),
                y=str(frame_y),
                width=str(width),
                height=str(height),
                fill="black",
                attrib={"data-role": "frame"},
            )
        for x, separator_y, width, height in _separator_segments(origin):
            job.append(f"BAR {x},{separator_y},{width},{height}")
            ET.SubElement(
                svg_group,
                "rect",
                x=str(x - origin),
                y=str(separator_y),
                width=str(width),
                height=str(height),
                fill="black",
                attrib={"data-role": "separator"},
            )

        def line(x, y, value, scale=1, *, centered=False, font="2"):
            value = _safe_text(value)
            advance = 16 if font == "3" else 12
            print_x = x - len(value) * advance * scale // 2 if centered else x
            job.append(f'TEXT {print_x},{y},"{font}",0,{scale},{scale},"{value}"')
            # TSPL scale is intentionally kept at the gallery value (font 0 ×6),
            # while the SVG preview uses the actual compact glyph footprint so
            # the body remains inside the 400-dot viewport.
            svg_font_size = 12 if font == "0" else (24 if font == "3" else 20) * scale
            svg_baseline = 10 if font == "0" else 17 * scale
            item = ET.SubElement(
                svg_group,
                "text",
                x=str(x - origin),
                y=str(y + svg_baseline),
                fill="black",
                attrib={"font-family": "monospace", "font-size": str(svg_font_size)},
            )
            if centered:
                item.set("text-anchor", "middle")
            item.text = value

        inventory_identity = code.startswith("INV-MESA-") or re.fullmatch(r"INV-\d+", code)
        if kind == "repesaje":
            pass
        elif kind == "identidad" and _is_union(unit):
            line(margin, 40, "UNIÓN DE MANGAS")
        elif kind == "identidad" and inventory_identity and unit.get("estado") != "RESERVADA":
            line(origin + LABEL_WIDTH_DOTS // 2, 40, "MANGA HUÉRFANA", centered=True)
        else:
            title = {"identidad": "IDENTIDAD DE MANGA", "pesaje": "PESAJE DE INVENTARIO", "repesaje": "REPESAJE DE INVENTARIO", "retorno": "RETORNO DE ARMADO"}[kind]
            line(margin, 40, title)
        # Repesaje es la variante Code128 de la galería. Su snapshot puede no
        # tener label/QR (stock preexistente), por lo que nunca deriva un QR.
        qr_payload = qr_value or code
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
        qr.add_data(qr_payload)
        qr.make()
        matrix = qr.get_matrix()
        # Keep a four-module quiet margin at the label foot while leaving all
        # operational text above the QR for the TE200's physical reader.
        cell = 3 if len(qr_payload) > 32 else 4
        size = len(matrix) * cell
        # Keep four quiet modules between the QR matrix and the frame's inner
        # lower edge; deriving this from the frame avoids a layout magic number.
        qr_y = FRAME_BOTTOM - FRAME_STROKE_DOTS + 1 - size - (4 * cell)
        if kind == "repesaje":
            center = origin + LABEL_WIDTH_DOTS // 2
            line(center, 33, code, centered=True, font="3")
            line(center, 78, "REPESAJE DE INVENTARIO", centered=True, font="2")
            line(origin + 10, 104, f"Pieza: {unit.get('pieza', '')}", scale=6, font="0")
            line(origin + 10, 124, f"Color: {unit.get('color', '')}", scale=6, font="0")
            date = str(unit.get("fecha") or "").replace("T", " ").split(" ")[0]
            if len(date) == 10 and date[4] == "-":
                date = f"{date[8:10]}/{date[5:7]}/{date[0:4]}"
            turno = unit.get("turno") or "SIN TURNO"
            line(origin + 10, 144, f"Fecha: {date} · Turno: {turno}", scale=6, font="0")
            line(origin + 10, 164, f"Bruto: {unit['bruto']} kg  Tara: {unit['tara']} kg", scale=6, font="0")
            line(origin + 10, 218, f"NETO: {unit['neto']} kg", scale=6, font="0")
            for bar_x, bar_y, bar_width, bar_height in _code128_b_bars(code, origin):
                job.append(f"BAR {bar_x},{bar_y},{bar_width},{bar_height}")
                ET.SubElement(
                    svg_group, "rect", x=str(bar_x - origin), y=str(bar_y),
                    width=str(bar_width), height=str(bar_height), fill="black",
                )
            line(center, 333, code, centered=True, font="2")
            return
        y = 72
        x = margin + (ink - size) // 2
        if len(code) * 12 > ink:
            raise ValueError("El código excede el ancho de la etiqueta")
        line(margin + (ink - len(code) * 12) // 2, y, code)
        y += 25
        for field in ("pieza", "color", "zona"):
            if unit.get(field):
                for part in textwrap.wrap(_safe_text(unit[field]), width=ink // 12):
                    line(margin, y, part)
                    y += 20
        if kind in {"pesaje", "repesaje"}:
            y += 4
            line(margin, y, f"Bruto {unit['bruto']} kg   Tara {unit['tara']} kg")
            y += 20
        if kind in {"pesaje", "repesaje", "retorno"}:
            y += 4
            net_label = f"Neto {unit['neto']} kg"
            net_zoom = 2 if y + 40 <= qr_y - (4 * cell) and len(net_label) * 24 <= ink else 1
            line(margin, y, net_label, net_zoom)
            y += 20 * net_zoom
        if y + (4 * cell) > qr_y:
            raise ValueError("El detalle excede el área imprimible de 50 × 50 mm")

        if kind == "repesaje":
            # Repesaje follows the 25/11 gallery: Code128 contains the same
            # visible OF-OT-M identity. The snapshot still exposes qr_value,
            # but this physical variant is deliberately barcode-first.
            barcode_x = origin + 78
            barcode_y = 250
            barcode_width = 244
            barcode_height = 64
            job.append(
                f'BARCODE {barcode_x},{barcode_y},"128",{barcode_height},1,0,2,2,"{_safe_text(code)}"'
            )
            # Deterministic preview bars mirror the native command footprint;
            # the printer remains the authority for Code128 encoding.
            seed = sum((index + 1) * ord(char) for index, char in enumerate(code))
            widths = [2 + ((seed + index * 7) % 3) for index in range(56)]
            total = sum(widths)
            cursor = barcode_x - origin
            for index, width in enumerate(widths):
                scaled = max(1, round(width * barcode_width / total))
                if index % 2 == 0:
                    ET.SubElement(svg_group, "rect", x=str(cursor), y=str(barcode_y), width=str(scaled), height=str(barcode_height), fill="black")
                cursor += scaled
            line(origin + LABEL_WIDTH_DOTS // 2, barcode_y + barcode_height + 7, code, centered=True)
        else:
            escaped_qr = _tspl_quoted(qr_payload)
            job.append(f'QRCODE {x},{qr_y},M,{cell},A,0,"{escaped_qr}"')
            svg_x = x - origin
            modules = "".join(
                f"M{svg_x + col * cell} {qr_y + row * cell}h{cell}v{cell}h-{cell}z"
                for row, cells in enumerate(matrix)
                for col, dark in enumerate(cells)
                if dark
            )
            ET.SubElement(svg_group, "path", d=modules)

    for origin in LABEL_ORIGINS if two_up else (24,):
        render_copy(origin)

    return "\r\n".join([*job, "PRINT 1,1", ""]) if output == "tspl" else ET.tostring(svg, encoding="unicode")
