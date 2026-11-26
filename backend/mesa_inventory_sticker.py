"""Render TSPL/SVG para stickers de la estación 2.

Las etiquetas de 50 x 50 mm usan la identidad completa de la manga como
payload Code 128-B. Las variantes ``identidad`` son una copia; ``pesaje``,
``repesaje`` y ``retorno`` conservan la salida 2-up de la TSC.
"""

import re
import textwrap
from xml.etree import ElementTree as ET


MEDIA = "50x50"
PAPER_WIDTH_DOTS = 872
LABEL_WIDTH_DOTS = 400
LABEL_HEIGHT_DOTS = 400
LABEL_ORIGINS = (24, 464)
FRAME_LEFT = 1
FRAME_TOP = 2
FRAME_RIGHT = 398
FRAME_BOTTOM = 398
FRAME_DASH_DOTS = 16
FRAME_GAP_DOTS = 8
FRAME_STROKE_DOTS = 2
BARCODE_QUIET_MODULES = 10
BARCODE_FRAME_INSET_DOTS = 3

# Code 128-B patterns, shared with the 25/11 gallery sample.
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
    module = next(
        (candidate for candidate in (2, 1)
         if one_dot_width * candidate
         + 2 * (BARCODE_QUIET_MODULES * candidate + BARCODE_FRAME_INSET_DOTS)
         <= LABEL_WIDTH_DOTS),
        None,
    )
    if module is None:
        raise ValueError("El código de manga excede el ancho imprimible de 50 × 50 mm")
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


def _safe_text(value):
    return " ".join(str(value).split()).replace('"', "'")


def _frame_segments(origin):
    left, right = origin + FRAME_LEFT, origin + FRAME_RIGHT
    top, bottom = FRAME_TOP, FRAME_BOTTOM
    step = FRAME_DASH_DOTS + FRAME_GAP_DOTS
    segments = []
    for offset in range(0, right - left, step):
        dash = min(FRAME_DASH_DOTS, right - left - offset)
        segments.extend(((left + offset, top, dash, FRAME_STROKE_DOTS),
                         (left + offset, bottom - FRAME_STROKE_DOTS + 1, dash, FRAME_STROKE_DOTS)))
    for offset in range(0, bottom - top, step):
        dash = min(FRAME_DASH_DOTS, bottom - top - offset)
        segments.extend(((left, top + offset, FRAME_STROKE_DOTS, dash),
                         (right - FRAME_STROKE_DOTS + 1, top + offset, FRAME_STROKE_DOTS, dash)))
    return segments


def _separator_segments(origin):
    left, right = origin + 10, origin + LABEL_WIDTH_DOTS - 10
    step = FRAME_DASH_DOTS + FRAME_GAP_DOTS
    return [(left + offset, 68, min(FRAME_DASH_DOTS, right - left - offset), FRAME_STROKE_DOTS)
            for offset in range(0, right - left, step)]


def _is_union(unit):
    return unit.get("es_union") is True or str(unit.get("codigo") or "").upper().startswith("UNION-")


def render_sticker(unit, kind, media, output, *, strict_qr=False):
    """Render an identity or measurement label.

    ``strict_qr`` remains part of the call contract for old callers. It is not
    applied to the four Code 128 variants because those labels intentionally
    carry the visible manga ID rather than a JSON/UUID QR payload.
    """
    del strict_qr
    if kind not in {"identidad", "pesaje", "repesaje", "retorno"} or media != MEDIA or output not in {"svg", "tspl"}:
        raise ValueError("Formato de etiqueta desconocido")
    code = unit.get("codigo", "")
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,48}", code):
        raise ValueError("Código de manga inválido")
    if kind in {"pesaje", "repesaje"} and any(unit.get(key) is None for key in ("bruto", "tara", "neto")):
        raise ValueError("Primero registre el pesaje")
    if kind == "retorno" and unit.get("neto") is None:
        raise ValueError("Primero registre el retorno")

    two_up = kind != "identidad"
    preview_width = PAPER_WIDTH_DOTS if two_up else LABEL_WIDTH_DOTS
    viewbox = f"0 0 {PAPER_WIDTH_DOTS} {LABEL_HEIGHT_DOTS}" if two_up else "24 0 400 400"
    svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width="109mm" if two_up else "50mm", height="50mm", viewBox=viewbox)
    ET.SubElement(svg, "rect", x="0", y="0", width=str(preview_width), height=str(LABEL_HEIGHT_DOTS), fill="white")
    job = ["SIZE 109 mm, 50 mm", "GAP 3 mm, 0 mm", "DIRECTION 1", "REFERENCE 0,0", "SET TEAR ON", "OFFSET 0 mm", "CODEPAGE UTF-8", "CLS"]

    def render_copy(origin):
        margin = origin + 34
        ink = LABEL_WIDTH_DOTS - 68
        center = origin + LABEL_WIDTH_DOTS // 2
        group = ET.SubElement(svg, "g", transform=f"translate({origin},0)")
        for x, y, width, height in _frame_segments(origin):
            job.append(f"BAR {x},{y},{width},{height}")
            ET.SubElement(group, "rect", x=str(x - origin), y=str(y), width=str(width), height=str(height), fill="black", attrib={"data-role": "frame"})
        for x, y, width, height in _separator_segments(origin):
            job.append(f"BAR {x},{y},{width},{height}")
            ET.SubElement(group, "rect", x=str(x - origin), y=str(y), width=str(width), height=str(height), fill="black", attrib={"data-role": "separator"})

        def line(x, y, value, scale=1, *, centered=False, font="2", bold=False):
            value = _safe_text(value)
            advance = 16 if font == "3" else 12
            print_x = x - len(value) * advance * scale // 2 if centered else x
            command = f'TEXT {print_x},{y},"{font}",0,{scale},{scale},"{value}"'
            job.append(command)
            if bold:
                job.append(f'TEXT {print_x + 1},{y},"{font}",0,{scale},{scale},"{value}"')
            svg_font_size = 12 if font == "0" else (24 if font == "3" else 20) * scale
            item = ET.SubElement(group, "text", x=str(x - origin), y=str(y + (10 if font == "0" else 17 * scale)), fill="black", attrib={"font-family": "monospace", "font-size": str(svg_font_size)})
            if centered:
                item.set("text-anchor", "middle")
            if bold:
                item.set("font-weight", "700")
            item.text = value

        if kind == "repesaje":
            # Fifth variant: preserve the deployed gallery geometry and copy.
            line(center, 33, code, centered=True, font="3")
            line(center, 78, "REPESAJE DE INVENTARIO", centered=True, font="2")
            line(origin + 10, 104, f"Pieza: {unit.get('pieza', '')}", scale=6, font="0")
            line(origin + 10, 124, f"Color: {unit.get('color', '')}", scale=6, font="0")
            date = str(unit.get("fecha") or "").replace("T", " ").split(" ")[0]
            if len(date) == 10 and date[4] == "-":
                date = f"{date[8:10]}/{date[5:7]}/{date[0:4]}"
            line(origin + 10, 144, f"Fecha: {date} · Turno: {unit.get('turno') or 'SIN TURNO'}", scale=6, font="0")
            line(origin + 10, 164, f"Bruto: {unit['bruto']} kg  Tara: {unit['tara']} kg", scale=6, font="0")
            line(origin + 10, 218, f"NETO: {unit['neto']} kg", scale=6, font="0")
            for bar_x, bar_y, bar_width, bar_height in _code128_b_bars(code, origin):
                job.append(f"BAR {bar_x},{bar_y},{bar_width},{bar_height}")
                ET.SubElement(group, "rect", x=str(bar_x - origin), y=str(bar_y), width=str(bar_width), height=str(bar_height), fill="black")
            line(center, 333, code, centered=True, font="2")
            return

        inventory_identity = code.upper().startswith("INV-")
        if kind == "identidad" and _is_union(unit):
            title = "UNIÓN DE MANGAS"
        elif kind == "identidad" and inventory_identity and unit.get("estado") != "RESERVADA":
            title = "MANGA HUÉRFANA"
        else:
            title = {"identidad": "IDENTIDAD DE MANGA", "pesaje": "PESAJE DE INVENTARIO", "retorno": "RETORNO DE ARMADO"}[kind]
        if len(code) * 16 <= LABEL_WIDTH_DOTS - 16:
            header_font = "3"
        elif len(code) * 12 <= LABEL_WIDTH_DOTS - 16:
            header_font = "2"
        else:
            raise ValueError("El código de manga no cabe en la cabecera de 50 × 50 mm")
        line(center, 33, code, centered=True, font=header_font, bold=True)
        line(center, 78, title, centered=True, font="2", bold=True)

        body_lines = []
        for field in ("pieza", "color", "zona"):
            if unit.get(field):
                body_lines.extend((part, 1) for part in textwrap.wrap(_safe_text(unit[field]), width=29))
        date = str(unit.get("fecha") or "").replace("T", " ").split(" ")[0]
        if len(date) == 10 and date[4] == "-":
            date = f"{date[8:10]}/{date[5:7]}/{date[0:4]}"
        turno = _safe_text(unit.get("turno")) if unit.get("turno") else ""
        if date and turno:
            body_lines.append((f"Fecha: {date} · Turno: {turno}", 1))
        elif date:
            body_lines.append((f"Fecha: {date}", 1))
        elif turno:
            body_lines.append((f"Turno: {turno}", 1))
        if kind == "pesaje":
            body_lines.extend(((f"Bruto {unit['bruto']} kg", 1), (f"Tara {unit['tara']} kg", 1)))
        if kind in {"pesaje", "retorno"}:
            net_label = f"Neto {unit['neto']} kg"
            net_zoom = 2 if len(net_label) * 24 <= LABEL_WIDTH_DOTS - 34 else 1
            body_lines.append((net_label, net_zoom))
        body_height = sum(20 * scale for _, scale in body_lines)
        barcode_y = max(250, 104 + body_height + 12)
        if barcode_y > 278:
            raise ValueError("El detalle excede el área imprimible de 50 × 50 mm")
        barcode_height = 64
        barcode = _code128_b_bars(code, origin, barcode_y, barcode_height)
        y = 104
        for body_value, scale in body_lines:
            line(margin, y, body_value, scale)
            y += 20 * scale
        for bar_x, bar_y, bar_width, bar_height in barcode:
            job.append(f"BAR {bar_x},{bar_y},{bar_width},{bar_height}")
            ET.SubElement(group, "rect", x=str(bar_x - origin), y=str(bar_y), width=str(bar_width), height=str(bar_height), fill="black")
        line(center, barcode_y + barcode_height + 7, code, centered=True, font="2", bold=True)

    for origin in LABEL_ORIGINS if two_up else (24,):
        render_copy(origin)
    return "\r\n".join([*job, "PRINT 1,1", ""]) if output == "tspl" else ET.tostring(svg, encoding="unicode")
