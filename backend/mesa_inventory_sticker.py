"""Render Station 2 inventory/return stickers as SVG and TSPL.

The SVG is the source of truth for both media.  TSPL is produced by
rasterising each 400 x 400 cell with Arial Narrow Bold and translating its
black runs into ``BAR`` commands; no printer-native text font is used.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import textwrap
from xml.etree import ElementTree as ET

MEDIA = "50x50"
PAPER_WIDTH_DOTS = 864
PAPER_HEIGHT_DOTS = 382
LABEL_WIDTH_DOTS = 400
LABEL_HEIGHT_DOTS = 400
LABEL_ORIGINS = (24, 464)
FRAME_LEFT = 1
FRAME_TOP = 9
FRAME_RIGHT = 398
FRAME_BOTTOM = 390
FRAME_DASH_DOTS = 16
FRAME_GAP_DOTS = 8
FRAME_STROKE_DOTS = 2
BARCODE_QUIET_MODULES = 10
BARCODE_FRAME_INSET_DOTS = 3
BODY_START_Y = 64
BARCODE_Y = 272
BARCODE_HEIGHT = 64
BARCODE_BODY_RULE_Y = 264
BARCODE_FOOT_Y = 338
DOCUMENT_FOOTER_Y = 360
DOCUMENT_FOOTER_HEIGHT = FRAME_BOTTOM - DOCUMENT_FOOTER_Y + 1
DOCUMENT_FOOTER_TEXT_Y = 364
# The TE200 roll used for the approved sample has a 23-dot blank band before
# the scan block and four spare dots before the inverted footer.  Keep these
# values in the renderer so SVG previews and TSPL share the same calibration.
COMPACT_CUT_START = 193
COMPACT_CUT_END = 216
COMPACT_CUT_DOTS = COMPACT_CUT_END - COMPACT_CUT_START
COMPACT_INSERT_AT = 336
COMPACT_INSERT_DOTS = 4
COMPACT_FRAME_BOTTOM = 341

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
    module = next((candidate for candidate in (2, 1) if one_dot_width * candidate + 2 * (BARCODE_QUIET_MODULES * candidate + BARCODE_FRAME_INSET_DOTS) <= LABEL_WIDTH_DOTS), None)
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
    step = FRAME_DASH_DOTS + FRAME_GAP_DOTS
    segments = []
    for offset in range(0, right - left, step):
        dash = min(FRAME_DASH_DOTS, right - left - offset)
        segments.extend(((left + offset, FRAME_TOP, dash, FRAME_STROKE_DOTS), (left + offset, FRAME_BOTTOM - FRAME_STROKE_DOTS + 1, dash, FRAME_STROKE_DOTS)))
    vertical_step = 23 if FRAME_BOTTOM - FRAME_TOP < 384 else step
    for offset in range(0, FRAME_BOTTOM - FRAME_TOP, vertical_step):
        dash = min(FRAME_DASH_DOTS, FRAME_BOTTOM - FRAME_TOP - offset)
        segments.extend(((left, FRAME_TOP + offset, FRAME_STROKE_DOTS, dash), (right - FRAME_STROKE_DOTS + 1, FRAME_TOP + offset, FRAME_STROKE_DOTS, dash)))
    return segments


def _separator_segments(origin, y):
    left, right = origin + 10, origin + LABEL_WIDTH_DOTS - 10
    step = FRAME_DASH_DOTS + FRAME_GAP_DOTS
    return [(left + offset, y, min(FRAME_DASH_DOTS, right - left - offset), FRAME_STROKE_DOTS) for offset in range(0, right - left, step)]


def _compact_cell_group(group):
    """Apply the measured TE200 vertical compaction to SVG and TSPL alike.

    The calibrated gap is deliberately kept free of dynamic content.  If a
    future layout places text in that gap, fail closed instead of clipping it.
    The dashed frame is structural and is clipped only at the new footer edge.
    """
    def map_y(value):
        value = int(value)
        if value < COMPACT_CUT_END:
            return value
        value -= COMPACT_CUT_DOTS
        if value >= COMPACT_INSERT_AT:
            value += COMPACT_INSERT_DOTS
        return value

    for node in list(group):
        role = node.attrib.get("data-role")
        if node.tag.rsplit("}", 1)[-1] == "text":
            baseline = int(node.attrib["y"])
            # Keep dynamic body rows intact; only the scan block and footer
            # move into the measured lower band.
            if baseline >= COMPACT_CUT_END:
                node.set("y", str(map_y(baseline)))
            continue
        if node.tag.rsplit("}", 1)[-1] != "rect":
            continue
        top = int(node.attrib["y"])
        bottom = top + int(node.attrib["height"])
        if role == "frame":
            if top >= COMPACT_FRAME_BOTTOM:
                group.remove(node)
                continue
            node.set("height", str(min(bottom, COMPACT_FRAME_BOTTOM) - top))
            continue
        if role == "document-footer":
            new_top, new_bottom = map_y(top), map_y(bottom)
        else:
            if bottom <= COMPACT_CUT_END:
                continue
            if top < COMPACT_CUT_END:
                # A dynamic rectangle in the body remains where it was; do
                # not crop it merely to satisfy the frame calibration.
                continue
            new_top, new_bottom = map_y(top), map_y(bottom)
        if new_bottom <= new_top:
            group.remove(node)
            continue
        node.set("y", str(new_top))
        node.set("height", str(new_bottom - new_top))


def _is_union(unit):
    return unit.get("es_union") is True or str(unit.get("codigo") or "").upper().startswith("UNION-")


def _date_and_shift(unit, *, preserve_missing_shift=False):
    date = str(unit.get("fecha") or "").replace("T", " ").split(" ")[0]
    if len(date) == 10 and date[4] == "-":
        date = f"{date[8:10]}/{date[5:7]}/{date[0:4]}"
    turno = _safe_text(unit.get("turno")) if unit.get("turno") else ""
    if preserve_missing_shift and date:
        return f"{date} · {turno or 'SIN TURNO'}"
    if preserve_missing_shift and not date and not turno:
        return "SIN TURNO"
    if date and turno:
        return f"{date} · {turno}"
    return date or turno


def _field_rows(label, value, *, width=31):
    if value is None or str(value).strip() == "":
        return []
    chunks = textwrap.wrap(_safe_text(value), width=width, break_long_words=True, break_on_hyphens=False) or [""]
    return [(label if index == 0 else "", chunk) for index, chunk in enumerate(chunks)]


def _net_display(value):
    try:
        net = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError("Formato de peso inválido") from error
    if not net.is_finite():
        raise ValueError("Formato de peso inválido")
    return f"{net.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f} kg"


def _document_title(unit, kind, code):
    if kind == "identidad" and _is_union(unit):
        return "UNIÓN DE MANGAS"
    if kind == "identidad" and code.upper().startswith("INV-") and unit.get("estado") != "RESERVADA":
        return "MANGA HUÉRFANA"
    return {"identidad": "IDENTIDAD DE MANGA", "pesaje": "PESAJE DE INVENTARIO", "repesaje": "REPESAJE DE INVENTARIO", "retorno": "RETORNO DE ARMADO"}[kind]


def _cell_svg(unit, kind):
    code = unit.get("codigo", "")
    svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width="400", height="400", viewBox="0 0 400 400")
    ET.SubElement(svg, "rect", x="0", y="0", width="400", height="400", fill="white")
    group = ET.SubElement(svg, "g")
    margin, right, center = 12, LABEL_WIDTH_DOTS - 12, LABEL_WIDTH_DOTS // 2

    def rect(x, y, width, height, role):
        ET.SubElement(group, "rect", x=str(x), y=str(y), width=str(width), height=str(height), fill="black", attrib={"data-role": role})

    for x, y, width, height in _frame_segments(0):
        rect(x, y, width, height, "frame")

    def line(x, y, value, font="2", *, centered=False, right_aligned=False, fill="black", svg_size=None, anchor_y=None):
        value = _safe_text(value)
        size = svg_size or {"0": 12, "1": 14, "2": 17, "3": 24}.get(font, 17)
        item = ET.SubElement(group, "text", x=str(x), y=str(anchor_y if anchor_y is not None else y + {"0": 10, "1": 11, "2": 17, "3": 20}.get(font, 17)), fill=fill, attrib={"font-family": "Arial Narrow, Arial", "font-stretch": "condensed", "font-weight": "700", "font-size": str(size)})
        if centered:
            item.set("text-anchor", "middle")
        elif right_aligned:
            item.set("text-anchor", "end")
        item.text = value

    def add_rules(rule_ys):
        seen = set()
        for y in rule_ys:
            if y in seen:
                continue
            seen.add(y)
            for x, rule_y, width, height in _separator_segments(0, y):
                rect(x, rule_y, width, height, "separator")

    title = _document_title(unit, kind, code)
    if len(code) * 16 <= LABEL_WIDTH_DOTS - 16:
        header_size = 24
    elif len(code) * 12 <= LABEL_WIDTH_DOTS - 16:
        header_size = 17
    else:
        raise ValueError("El código de manga no cabe en la cabecera de 50 × 50 mm")
    line(center, 16, code, centered=True, svg_size=header_size)

    product_rows = []
    for label, field in (("PIEZA", "pieza"), ("COLOR", "color")):
        product_rows.extend(_field_rows(label, unit.get(field)))
    context_rows = _field_rows("ZONA", unit.get("zona"))
    if snapshot := _date_and_shift(unit, preserve_missing_shift=kind == "repesaje"):
        context_rows.extend(_field_rows("FECHA/TURNO", snapshot))
    weight_rows = []
    if kind in {"pesaje", "repesaje"}:
        weight_rows.extend(_field_rows("BRUTO/TARA", f"{unit['bruto']} / {unit['tara']} kg"))
    all_rows = [*product_rows, *context_rows, *weight_rows]
    max_rows = 8 if kind == "identidad" else 7
    if len(all_rows) > max_rows:
        raise ValueError("El detalle excede el área imprimible de 50 × 50 mm")

    y = BODY_START_Y
    row_rule_ys = [45]

    def render_rows(rows):
        nonlocal y
        for label, value in rows:
            value_font = "2" if len(value) <= 20 else "1"
            if label:
                line(margin, y, label, font="1")
            # Sample B keeps every right-hand value on x=124.
            line(124, y, value, font=value_font)
            y += 16 if value_font == "1" else 22

    render_rows(product_rows)
    if product_rows and (context_rows or weight_rows or kind in {"pesaje", "retorno", "repesaje"}):
        row_rule_ys.append(y + 3)
        y += 10
    render_rows(context_rows)
    if context_rows and weight_rows:
        row_rule_ys.append(y + 3)
        y += 10
    render_rows(weight_rows)

    if kind in {"pesaje", "repesaje", "retorno"}:
        net = _net_display(unit["neto"])
        net_top = max(y + 8, 220)
        row_rule_ys.append(net_top)
        # Centre the label/value in the measured 220..264 band (sample B).
        net_center = (net_top + 2 + BARCODE_BODY_RULE_Y) // 2
        line(margin, net_top, "PESO NETO", font="1", anchor_y=net_center + 5)
        line(right, net_top, net, right_aligned=True, svg_size=39, anchor_y=net_center + 10)
        if net_top + 24 > BARCODE_BODY_RULE_Y - 4:
            raise ValueError("El detalle excede el área imprimible de 50 × 50 mm")
    elif y > BARCODE_BODY_RULE_Y - 4:
        raise ValueError("El detalle excede el área imprimible de 50 × 50 mm")
    add_rules([*row_rule_ys, BARCODE_BODY_RULE_Y])

    for bar_x, bar_y, bar_width, bar_height in _code128_b_bars(code, 0, BARCODE_Y, BARCODE_HEIGHT):
        rect(bar_x, bar_y, bar_width, bar_height, "barcode")
    line(center, BARCODE_FOOT_Y, code, centered=True, svg_size=17)

    # Full-width footer: cover the bottom frame edge while retaining one dot
    # of white support margin outside the frame.
    ET.SubElement(group, "rect", x=str(FRAME_LEFT), y=str(DOCUMENT_FOOTER_Y), width=str(FRAME_RIGHT - FRAME_LEFT + 1), height=str(DOCUMENT_FOOTER_HEIGHT), fill="black", attrib={"data-role": "document-footer"})
    line(center, DOCUMENT_FOOTER_TEXT_Y, title, centered=True, fill="white", svg_size=20)
    _compact_cell_group(group)
    return ET.tostring(svg, encoding="unicode")


def _full_svg(unit, kind, two_up):
    width = PAPER_WIDTH_DOTS if two_up else LABEL_WIDTH_DOTS
    viewbox = f"0 0 {PAPER_WIDTH_DOTS} {PAPER_HEIGHT_DOTS}" if two_up else "0 0 400 400"
    svg = ET.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="108mm" if two_up else "50mm",
        height="47.75mm" if two_up else "50mm",
        viewBox=viewbox,
    )
    ET.SubElement(svg, "rect", x="0", y="0", width=str(width), height=str(PAPER_HEIGHT_DOTS if two_up else LABEL_HEIGHT_DOTS), fill="white")
    cell = ET.fromstring(_cell_svg(unit, kind))
    cell_group = cell.find("{http://www.w3.org/2000/svg}g")
    for origin in LABEL_ORIGINS if two_up else (0,):
        group = ET.SubElement(svg, "g", transform=f"translate({origin},0)")
        group.extend([ET.fromstring(ET.tostring(node, encoding="unicode")) for node in cell_group])
    return ET.tostring(svg, encoding="unicode")


def _to_tspl(unit, kind, two_up):
    from plant_label_graphics import svg_commands
    job = ["SIZE 864 dot,382 dot", "GAP 45 dot,0 dot", "DIRECTION 1", "REFERENCE 0,0", "SET TEAR ON", "OFFSET 0 mm", "CODEPAGE UTF-8", "CLS"]
    cell = _cell_svg(unit, kind)
    origins = LABEL_ORIGINS if two_up else (LABEL_ORIGINS[0],)
    for origin in origins:
        commands = svg_commands(cell, origin)
        if commands:
            job.append(commands)
    return "\r\n".join([*job, "PRINT 1,1", ""])


def render_sticker(unit, kind, media, output, *, strict_qr=False):
    """Render identity, weighing, union, return or reweigh-compatible labels."""
    del strict_qr  # compatibility with old callers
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
    return _full_svg(unit, kind, two_up) if output == "svg" else _to_tspl(unit, kind, two_up)


__all__ = ["render_sticker", "_code128_b_bars"]


