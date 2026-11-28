import base64
from io import BytesIO
from xml.etree import ElementTree as ET

import pytest
from PIL import Image, ImageChops, ImageDraw

from mesa_inventory_sticker import _code128_b_bars, render_sticker
from plant_label_graphics import svg_preview


UNIT = {
    "codigo": "INV-000123",
    "pieza": "Base de regadera",
    "color": "Lila sólido",
    "zona": "Almacén de armado – 3.er piso",
    "bruto": "9.300",
    "tara": "1.500",
    "neto": "7.800",
}


def tspl_bars(tspl):
    return [tuple(map(int, line[4:].split(","))) for line in tspl.splitlines() if line.startswith("BAR ")]


def barcode_bars(tspl, origin):
    return [bar for bar in tspl_bars(tspl) if bar[0] >= origin and bar[0] < origin + 400 and bar[1] == 249 and bar[3] == 64]


def text_nodes(svg):
    root = ET.fromstring(svg)
    return [node for node in root.iter("{http://www.w3.org/2000/svg}text")]


def first_cell_svg(full_svg):
    root = ET.fromstring(full_svg)
    group = root.find("{http://www.w3.org/2000/svg}g")
    cell = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width="400", height="400", viewBox="0 0 400 400")
    ET.SubElement(cell, "rect", x="0", y="0", width="400", height="400", fill="white")
    cell.extend(list(group))
    return ET.tostring(cell, encoding="unicode")


def preview_pixels(cell_svg):
    preview = ET.fromstring(svg_preview(cell_svg))
    encoded = preview.find("{http://www.w3.org/2000/svg}image").attrib["href"].split(",", 1)[1]
    with Image.open(BytesIO(base64.b64decode(encoded))) as image:
        return image.convert("1")


def emitted_pixels(tspl, origin):
    image = Image.new("1", (400, 400), 1)
    draw = ImageDraw.Draw(image)
    for line in tspl.splitlines():
        if not line.startswith("BAR "):
            continue
        x, y, width, height = map(int, line[4:].split(","))
        draw.rectangle((x - origin, y, x - origin + width - 1, y + height - 1), fill=0)
    return image.convert("L")


@pytest.mark.parametrize(
    "kind, code, title, copies",
    [
        ("identidad", "INV-000123", "MANGA HUÉRFANA", 1),
        ("identidad", "UNION-000123", "UNIÓN DE MANGAS", 1),
        ("identidad", "INV-RESERVADA", "IDENTIDAD DE MANGA", 1),
        ("pesaje", "INV-000123", "PESAJE DE INVENTARIO", 2),
        ("retorno", "OF000129-OT123456-M004", "RETORNO DE ARMADO", 2),
        ("repesaje", "OF000129-OT123456-M004", "REPESAJE DE INVENTARIO", 2),
    ],
)
def test_five_station_variants_use_svg_arial_and_code128(kind, code, title, copies):
    unit = {**UNIT, "codigo": code, "neto": 2.125 if kind == "retorno" else UNIT["neto"]}
    if kind == "identidad" and code.endswith("RESERVADA"):
        unit["estado"] = "RESERVADA"
    tspl = render_sticker(unit, kind, "50x50", "tspl", strict_qr=True)
    svg = render_sticker(unit, kind, "50x50", "svg", strict_qr=True)
    assert "QRCODE" not in tspl
    assert "TEXT " not in tspl
    assert "REVERSE " not in tspl
    assert tspl.startswith("SIZE 864 dot,382 dot\r\nGAP 45 dot,0 dot\r\n")
    assert tspl.count("PRINT 1,1") == 1
    nodes = text_nodes(svg)
    assert all(node.attrib["font-family"].startswith("Arial Narrow") for node in nodes)
    assert all(node.attrib["font-stretch"] == "condensed" and node.attrib["font-weight"] == "700" for node in nodes)
    assert sum(node.text == title for node in nodes) == copies
    assert svg.startswith('<svg xmlns:ns0="http://www.w3.org/2000/svg"') or 'xmlns="http://www.w3.org/2000/svg"' in svg
    for origin in ((24,) if copies == 1 else (24, 464)):
        assert barcode_bars(tspl, origin) == _code128_b_bars(code, origin, 249, 64)


@pytest.mark.parametrize("kind", ["pesaje", "retorno", "repesaje"])
def test_net_is_half_up_two_decimals_and_39_dot_arial_narrow(kind):
    unit = {**UNIT, "neto": "2.125"}
    if kind == "repesaje":
        unit["codigo"] = "OF000129-OT563-M004"
    svg = render_sticker(unit, kind, "50x50", "svg")
    nodes = text_nodes(svg)
    values = [node for node in nodes if node.text == "2.13 kg"]
    assert len(values) == 2
    assert all(node.attrib["font-size"] == "39" and node.attrib.get("text-anchor") == "end" for node in values)
    labels = [node for node in nodes if node.text == "PESO NETO"]
    assert len(labels) == 2
    assert {int(node.attrib["x"]) for node in values} == {388}
    assert {int(node.attrib["x"]) for node in labels} == {12}
    assert {int(node.attrib["y"]) for node in values} == {230}
    assert {int(node.attrib["y"]) for node in labels} == {225}


def test_identity_preview_keeps_the_complete_400_dot_cell():
    svg = ET.fromstring(render_sticker({**UNIT, "codigo": "INV-ONEUP"}, "identidad", "50x50", "svg"))
    frame = [node for node in svg.iter("{http://www.w3.org/2000/svg}rect") if node.attrib.get("data-role") == "frame"]
    assert min(int(node.attrib["x"]) for node in frame) == 1
    assert max(int(node.attrib["x"]) + int(node.attrib["width"]) - 1 for node in frame) == 398


def test_two_up_preview_and_tspl_use_the_approved_te200_medium():
    svg = render_sticker(UNIT, "pesaje", "50x50", "svg")
    assert 'viewBox="0 0 864 382"' in svg
    assert 'width="108mm"' in svg
    assert 'height="47.75mm"' in svg
    tspl = render_sticker(UNIT, "pesaje", "50x50", "tspl")
    assert tspl.startswith("SIZE 864 dot,382 dot\r\nGAP 45 dot,0 dot\r\n")


@pytest.mark.parametrize("kind", ["identidad", "pesaje", "retorno", "repesaje"])
def test_procedural_cells_use_the_approved_398_by_363_dot_exterior(kind):
    unit = {**UNIT, "codigo": "OF000129-OT563-M004" if kind != "identidad" else "INV-APPROVED"}
    if kind in {"pesaje", "retorno", "repesaje"}:
        unit.update(bruto="18.600", tara="0.100", neto="18.500")
    if kind == "retorno":
        unit.pop("bruto", None)
        unit.pop("tara", None)
    svg = ET.fromstring(render_sticker(unit, kind, "50x50", "svg"))
    cell = first_cell_svg(ET.tostring(svg, encoding="unicode"))
    root = ET.fromstring(cell)
    black = Image.new("1", (400, 400), 1)
    draw = ImageDraw.Draw(black)
    for node in root.iter("{http://www.w3.org/2000/svg}rect"):
        if node.attrib.get("fill") != "black":
            continue
        x, y = int(node.attrib["x"]), int(node.attrib["y"])
        width, height = int(node.attrib["width"]), int(node.attrib["height"])
        draw.rectangle((x, y, x + width - 1, y + height - 1), fill=0)
    assert ImageChops.invert(black.convert("L")).getbbox() == (1, 9, 399, 372)


@pytest.mark.parametrize(
    "kind, unit, origin",
    [
        ("identidad", {**UNIT, "codigo": "INV-PIXEL"}, 24),
        ("pesaje", {**UNIT, "neto": "18.495"}, 24),
        ("retorno", {**UNIT, "codigo": "OF000129-OT563-M004", "neto": "4.805"}, 24),
        ("repesaje", {**UNIT, "codigo": "OF000129-OT563-M004", "neto": "8.005"}, 24),
    ],
)
def test_emitted_tspl_pixels_match_the_preview_source(kind, unit, origin):
    svg = render_sticker(unit, kind, "50x50", "svg")
    tspl = render_sticker(unit, kind, "50x50", "tspl")
    expected = preview_pixels(first_cell_svg(svg))
    actual = emitted_pixels(tspl, origin)
    assert ImageChops.difference(expected, actual).getbbox() is None


def test_emitted_long_rows_leave_three_dots_around_the_39_dot_net_value():
    unit = {
        **UNIT,
        "codigo": "OF000129-OT123456-M004",
        "pieza": "A" * 27,
        "color": "B" * 54,
        "zona": "C" * 54,
        "neto": "2.125",
    }
    svg = render_sticker(unit, "retorno", "50x50", "svg")
    emitted = emitted_pixels(render_sticker(unit, "retorno", "50x50", "tspl"), 24)
    root = ET.fromstring(first_cell_svg(svg))
    separators = sorted({int(node.attrib["y"]) for node in root.iter("{http://www.w3.org/2000/svg}rect") if node.attrib.get("data-role") == "separator"})
    top, bottom = separators[-2:]
    ink = ImageChops.invert(emitted.crop((120, top + 2, 390, bottom))).getbbox()
    assert ink is not None
    assert ink[1] >= 3
    assert bottom - (top + 2) - ink[3] >= 3


@pytest.mark.parametrize("value, expected", [(2.124, "2.12 kg"), (2.125, "2.13 kg"), (2.126, "2.13 kg")])
def test_net_display_accepts_numbers_without_mutating_snapshot(value, expected):
    unit = {**UNIT, "neto": value}
    svg = render_sticker(unit, "retorno", "50x50", "svg")
    assert sum(node.text == expected for node in text_nodes(svg)) == 2
    assert unit["neto"] == value


def test_human_fields_are_preserved_without_json_payload_and_values_use_x124():
    svg = render_sticker({**UNIT, "qr_value": '{"v":1,"label_id":"x"}'}, "pesaje", "50x50", "svg", strict_qr=True)
    assert "Base de regadera" in svg
    assert "Lila sólido" in svg
    assert "Almacén de armado" in svg
    assert '{"v"' not in svg
    assert {node.attrib["x"] for node in text_nodes(svg) if node.text in {"Base de regadera", "Lila sólido", "Almacén de armado – 3.er piso"}} == {"124"}


def test_footer_is_wall_to_wall_through_bottom_frame_edge_for_all_variants():
    samples = [
        ("identidad", {**UNIT, "codigo": "INV-FOOT"}, 24),
        ("identidad", {**UNIT, "codigo": "UNION-FOOT", "es_union": True}, 24),
        ("pesaje", UNIT, 24),
        ("retorno", {**UNIT, "codigo": "OF000129-OT563-M004", "neto": "2.125"}, 24),
        ("repesaje", {**UNIT, "codigo": "OF000129-OT563-M004"}, 24),
    ]
    for kind, unit, origin in samples:
        bars = tspl_bars(render_sticker(unit, kind, "50x50", "tspl"))
        for y in (341, 370, 371):
            spans = sorted((x, x + width) for x, top, width, height in bars if top <= y < top + height and origin + 1 <= x < origin + 399)
            merged = []
            for left, right in spans:
                if merged and left <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], right))
                else:
                    merged.append((left, right))
            assert any(left <= origin + 1 and right >= origin + 399 for left, right in merged), (kind, y)


def test_code128_quiet_zone_is_symmetric_for_long_ids():
    for code in ("INV-123456789", "INV-1234567890"):
        bars = barcode_bars(render_sticker({**UNIT, "codigo": code}, "pesaje", "50x50", "tspl"), 24)
        left = min(x for x, _, _, _ in bars) - 24
        right = 424 - max(x + width for x, _, width, _ in bars)
        assert abs(left - right) <= 1
        assert left >= 13


def test_long_snapshots_keep_previous_row_limits_and_fail_closed_when_dense():
    identity = {"codigo": "INV-ROWS", "pieza": "A" * 27, "color": "B" * 81, "zona": "C" * 108}
    retorno = {**identity, "codigo": "OF000129-OT123456-M004", "color": "B" * 54, "zona": "C" * 54, "neto": "2.125"}
    assert len(text_nodes(render_sticker(identity, "identidad", "50x50", "svg"))) >= 8
    assert len(text_nodes(render_sticker(retorno, "retorno", "50x50", "svg"))) >= 7
    dense = {"codigo": "INV-DENSE", "pieza": "P" * 31, "color": "C" * 93, "zona": "Z" * 124, "fecha": "2026-11-26", "turno": "Noche"}
    with pytest.raises(ValueError, match="detalle excede"):
        render_sticker(dense, "identidad", "50x50", "svg")


def test_invalid_code_format_or_missing_measurement_fails_closed():
    with pytest.raises(ValueError, match="Código de manga inválido"):
        render_sticker({**UNIT, "codigo": "OF000129-OT123456-M004\nPRINT 2"}, "identidad", "50x50", "svg")
    with pytest.raises(ValueError, match="no cabe en la cabecera"):
        render_sticker({**UNIT, "codigo": "INV-" + "A" * 44}, "identidad", "50x50", "svg")
    with pytest.raises(ValueError, match="Primero registre"):
        render_sticker({**UNIT, "neto": None}, "retorno", "50x50", "svg")
    with pytest.raises(ValueError, match="Formato de peso"):
        render_sticker({**UNIT, "neto": "no-es-peso"}, "retorno", "50x50", "svg")


def test_dated_and_repeso_historical_fields_remain_compatible():
    dated = render_sticker({**UNIT, "fecha": "2026-11-25T10:00:00Z", "turno": "Día"}, "identidad", "50x50", "svg")
    assert "25/11/2026" in dated and "Día" in dated
    repeso = render_sticker({**UNIT, "codigo": "OF000129-OT563-M004", "fecha": "2026-11-25"}, "repesaje", "50x50", "svg")
    assert "SIN TURNO" in repeso


