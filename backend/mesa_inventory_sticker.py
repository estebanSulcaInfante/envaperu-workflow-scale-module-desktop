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
BODY_START_Y = 112
BARCODE_Y = 282
BARCODE_HEIGHT = 64
BARCODE_BODY_RULE_Y = 274
BARCODE_FOOT_Y = 353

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


def _separator_segments(origin, y):
    left, right = origin + 10, origin + LABEL_WIDTH_DOTS - 10
    step = FRAME_DASH_DOTS + FRAME_GAP_DOTS
    return [(left + offset, y, min(FRAME_DASH_DOTS, right - left - offset), FRAME_STROKE_DOTS)
            for offset in range(0, right - left, step)]


def _is_union(unit):
    return unit.get("es_union") is True or str(unit.get("codigo") or "").upper().startswith("UNION-")


def _date_and_shift(unit):
    date = str(unit.get("fecha") or "").replace("T", " ").split(" ")[0]
    if len(date) == 10 and date[4] == "-":
        date = f"{date[8:10]}/{date[5:7]}/{date[0:4]}"
    turno = _safe_text(unit.get("turno")) if unit.get("turno") else ""
    if date and turno:
        return f"{date} · {turno}"
    return date or turno


def _field_rows(label, value, *, width=31):
    """Return compact secondary-label rows without truncating a snapshot."""
    if value is None or str(value).strip() == "":
        return []
    chunks = textwrap.wrap(_safe_text(value), width=width, break_long_words=True,
                           break_on_hyphens=False) or [""]
    return [(label if index == 0 else "", chunk) for index, chunk in enumerate(chunks)]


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
        margin = origin + 12
        right = origin + LABEL_WIDTH_DOTS - 12
        center = origin + LABEL_WIDTH_DOTS // 2
        group = ET.SubElement(svg, "g", transform=f"translate({origin},0)")
        for x, y, width, height in _frame_segments(origin):
            job.append(f"BAR {x},{y},{width},{height}")
            ET.SubElement(group, "rect", x=str(x - origin), y=str(y), width=str(width), height=str(height), fill="black", attrib={"data-role": "frame"})

        def line(x, y, value, scale=1, *, centered=False, right_aligned=False, font="2", bold=False):
            value = _safe_text(value)
            advance = {"0": 6, "1": 8, "2": 12, "3": 16}.get(font, 12)
            width = len(value) * advance * scale
            if centered:
                print_x = x - width // 2
            elif right_aligned:
                print_x = x - width
            else:
                print_x = x
            command = f'TEXT {print_x},{y},"{font}",0,{scale},{scale},"{value}"'
            job.append(command)
            if bold:
                job.append(f'TEXT {print_x + 1},{y},"{font}",0,{scale},{scale},"{value}"')
            svg_font_size = {"0": 12, "1": 14, "2": 17, "3": 24}.get(font, 17) * scale
            svg_baseline = {"0": 10, "1": 11, "2": 17, "3": 20}.get(font, 17) * scale
            item = ET.SubElement(group, "text", x=str(x - origin), y=str(y + svg_baseline), fill="black", attrib={"font-family": "monospace", "font-size": str(svg_font_size)})
            if centered:
                item.set("text-anchor", "middle")
            elif right_aligned:
                item.set("text-anchor", "end")
            if bold:
                item.set("font-weight", "700")
            item.text = value

        def add_rules(rule_ys):
            seen = set()
            for y in rule_ys:
                if y in seen:
                    continue
                seen.add(y)
                for x, rule_y, width, height in _separator_segments(origin, y):
                    job.append(f"BAR {x},{rule_y},{width},{height}")
                    ET.SubElement(group, "rect", x=str(x - origin), y=str(rule_y), width=str(width), height=str(height), fill="black", attrib={"data-role": "separator"})

        if kind == "repesaje":
            # Fifth variant: keep the deployed specimen as a compatibility
            # fixture while the four E2 review labels use the new bands.
            for x, y, width, height in _separator_segments(origin, 68):
                job.append(f"BAR {x},{y},{width},{height}")
                ET.SubElement(group, "rect", x=str(x - origin), y=str(y), width=str(width), height=str(height), fill="black", attrib={"data-role": "separator"})

            def legacy_line(x, y, value, scale=1, *, centered=False, font="2", bold=False):
                value = _safe_text(value)
                advance = 16 if font == "3" else 12
                print_x = x - len(value) * advance * scale // 2 if centered else x
                job.append(f'TEXT {print_x},{y},"{font}",0,{scale},{scale},"{value}"')
                if bold:
                    job.append(f'TEXT {print_x + 1},{y},"{font}",0,{scale},{scale},"{value}"')
                svg_font_size = 12 if font == "0" else (24 if font == "3" else 20) * scale
                item = ET.SubElement(group, "text", x=str(x - origin), y=str(y + (10 if font == "0" else 17 * scale)), fill="black", attrib={"font-family": "monospace", "font-size": str(svg_font_size)})
                if centered:
                    item.set("text-anchor", "middle")
                if bold:
                    item.set("font-weight", "700")
                item.text = value

            legacy_line(center, 33, code, centered=True, font="3")
            legacy_line(center, 78, "REPESAJE DE INVENTARIO", centered=True, font="2")
            legacy_line(origin + 10, 104, f"Pieza: {unit.get('pieza', '')}", scale=6, font="0")
            legacy_line(origin + 10, 124, f"Color: {unit.get('color', '')}", scale=6, font="0")
            date = str(unit.get("fecha") or "").replace("T", " ").split(" ")[0]
            if len(date) == 10 and date[4] == "-":
                date = f"{date[8:10]}/{date[5:7]}/{date[0:4]}"
            legacy_line(origin + 10, 144, f"Fecha: {date} · Turno: {unit.get('turno') or 'SIN TURNO'}", scale=6, font="0")
            legacy_line(origin + 10, 164, f"Bruto: {unit['bruto']} kg  Tara: {unit['tara']} kg", scale=6, font="0")
            legacy_line(origin + 10, 218, f"NETO: {unit['neto']} kg", scale=6, font="0")
            for bar_x, bar_y, bar_width, bar_height in _code128_b_bars(code, origin):
                job.append(f"BAR {bar_x},{bar_y},{bar_width},{bar_height}")
                ET.SubElement(group, "rect", x=str(bar_x - origin), y=str(bar_y), width=str(bar_width), height=str(bar_height), fill="black")
            legacy_line(center, 333, code, centered=True, font="2")
            return

        inventory_identity = code.upper().startswith("INV-")
        if kind == "identidad" and _is_union(unit):
            title = "UNIÓN DE MANGAS"
        elif kind == "identidad" and inventory_identity and unit.get("estado") != "RESERVADA":
            title = "MANGA HUÉRFANA"
        else:
            title = {"identidad": "IDENTIDAD DE MANGA", "pesaje": "PESAJE DE INVENTARIO", "repesaje": "REPESAJE DE INVENTARIO", "retorno": "RETORNO DE ARMADO"}[kind]
        if len(code) * 16 <= LABEL_WIDTH_DOTS - 16:
            header_font = "3"
        elif len(code) * 12 <= LABEL_WIDTH_DOTS - 16:
            header_font = "2"
        else:
            raise ValueError("El código de manga no cabe en la cabecera de 50 × 50 mm")
        line(center, 16, code, centered=True, font=header_font, bold=True)
        line(center, 53, title, centered=True, font="2", bold=True)

        # The body follows the E1 band language: compact secondary labels,
        # shared operational rows, then a dedicated weight band. Values are
        # wrapped from the snapshot; no plant data is invented or truncated.
        product_rows = []
        for label, field in (("PIEZA", "pieza"), ("COLOR", "color")):
            product_rows.extend(_field_rows(label, unit.get(field)))
        context_rows = []
        context_rows.extend(_field_rows("ZONA", unit.get("zona")))
        if snapshot := _date_and_shift(unit):
            context_rows.extend(_field_rows("FECHA/TURNO", snapshot))
        weight_rows = []
        if kind == "pesaje":
            weight_rows.extend(_field_rows("BRUTO/TARA", f"{unit['bruto']} / {unit['tara']} kg"))

        all_rows = [*product_rows, *context_rows, *weight_rows]
        max_rows = 8 if kind == "identidad" else 7
        if len(all_rows) > max_rows:
            raise ValueError("El detalle excede el área imprimible de 50 × 50 mm")

        y = BODY_START_Y
        row_rule_ys = [45, 79]

        def render_rows(rows):
            nonlocal y
            for label, value in rows:
                value_font = "2" if len(value) <= 20 else "1"
                if label:
                    line(margin, y, label, font="1", bold=True)
                line(margin + 100, y, value, font=value_font)
                y += 16 if value_font == "1" else 22

        render_rows(product_rows)
        if product_rows and (context_rows or weight_rows or kind in {"pesaje", "retorno"}):
            row_rule_ys.append(y + 3)
            y += 10
        render_rows(context_rows)
        if context_rows and weight_rows:
            row_rule_ys.append(y + 3)
            y += 10
        render_rows(weight_rows)

        if kind in {"pesaje", "retorno"}:
            # The net label stays left while its value uses a larger, right
            # aligned type, matching the E1 composition and avoiding overlap.
            net_y = max(y + 8, 240)
            row_rule_ys.append(net_y - 4)
            line(margin, net_y, "PESO NETO", font="1", bold=True)
            line(right, net_y - 2, f"{unit['neto']} kg", font="3", right_aligned=True, bold=True)
            if net_y + 24 > BARCODE_BODY_RULE_Y - 4:
                raise ValueError("El detalle excede el área imprimible de 50 × 50 mm")
        elif y > BARCODE_BODY_RULE_Y - 4:
            raise ValueError("El detalle excede el área imprimible de 50 × 50 mm")
        # One consistent dashed separator closes the content band and starts
        # the scan block. The barcode and its human-readable ID remain one
        # uninterrupted block.
        add_rules([*row_rule_ys, BARCODE_BODY_RULE_Y])

        barcode = _code128_b_bars(code, origin, BARCODE_Y, BARCODE_HEIGHT)
        for bar_x, bar_y, bar_width, bar_height in barcode:
            job.append(f"BAR {bar_x},{bar_y},{bar_width},{bar_height}")
            ET.SubElement(group, "rect", x=str(bar_x - origin), y=str(bar_y), width=str(bar_width), height=str(bar_height), fill="black", attrib={"data-role": "barcode"})
        line(center, BARCODE_FOOT_Y, code, centered=True, font="2", bold=True)

    for origin in LABEL_ORIGINS if two_up else (24,):
        render_copy(origin)
    return "\r\n".join([*job, "PRINT 1,1", ""]) if output == "tspl" else ET.tostring(svg, encoding="unicode")
