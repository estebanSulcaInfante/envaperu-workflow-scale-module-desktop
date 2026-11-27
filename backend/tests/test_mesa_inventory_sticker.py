import re
from math import gcd
from xml.etree import ElementTree as ET

import pytest

from mesa_inventory_sticker import _code128_b_bars, render_sticker


UNIT = {
    "codigo": "INV-000123",
    "pieza": "Base de regadera",
    "color": "Lila sólido",
    "zona": "Almacén de armado – 3.er piso",
    "bruto": "9.300",
    "tara": "1.500",
    "neto": "7.800",
}


def bars_at(tspl, *, origin, y=None, height=64):
    return [
        tuple(map(int, match.groups()))
        for line in tspl.splitlines()
        if (match := re.match(r"BAR (\d+),(\d+),(\d+),(\d+)$", line))
        and int(match.group(1)) >= origin
        and (y is None or int(match.group(2)) == y)
        and int(match.group(4)) == height
    ]


@pytest.mark.parametrize(
    "kind, code, title, expected_copies",
    [
        ("identidad", "INV-000123", "MANGA HUÉRFANA", 1),
        ("identidad", "UNION-000123", "UNIÓN DE MANGAS", 1),
        ("pesaje", "INV-000123", "PESAJE DE INVENTARIO", 2),
        ("retorno", "OF000129-OT123456-M004", "RETORNO DE ARMADO", 2),
    ],
)
def test_four_station_two_labels_use_exact_code128_identity(kind, code, title, expected_copies):
    unit = {**UNIT, "codigo": code, "neto": "2.125" if kind == "retorno" else UNIT["neto"]}
    tspl = render_sticker(unit, kind, "50x50", "tspl", strict_qr=True)
    svg = ET.fromstring(render_sticker(unit, kind, "50x50", "svg", strict_qr=True))

    assert "QRCODE" not in tspl
    assert "{" not in tspl
    assert tspl.startswith("SIZE 109 mm, 50 mm\r\n")
    assert tspl.count("PRINT 1,1") == 1
    assert tspl.count(f'"{code}"') >= expected_copies * 2
    # The document type is now only emitted in the bold footer (two native
    # TEXT commands per copy), leaving the header reserved for the literal ID.
    assert tspl.count(f'"{title}"') == expected_copies * 2
    assert svg.attrib["width"] == ("50mm" if expected_copies == 1 else "109mm")
    assert svg.attrib["height"] == "50mm"

    origins = (24,) if expected_copies == 1 else (24, 464)
    for origin in origins:
        actual = [bar for bar in bars_at(tspl, origin=origin) if origin <= bar[0] < origin + 400]
        actual_y = {bar[1] for bar in actual}
        assert len(actual_y) == 1
        expected = _code128_b_bars(code, origin, min(actual_y))
        assert actual == expected
    assert len([rect for rect in svg.iter("{http://www.w3.org/2000/svg}rect") if rect.attrib.get("data-role") == "separator"]) >= 3 * 16 * expected_copies


@pytest.mark.parametrize("code", ["INV-000123", "UNION-000123", "OF000129-OT123456-M004"])
def test_header_and_foot_keep_complete_id_centered_and_bold(code):
    kind = "retorno" if code.startswith("OF") else "identidad"
    unit = {**UNIT, "codigo": code, "neto": "2.125"}
    tspl = render_sticker(unit, kind, "50x50", "tspl", strict_qr=True)
    header = re.findall(r'^TEXT (\d+),16,"[23]",0,1,1,"' + re.escape(code) + r'"\r?$', tspl, re.M)
    foot = re.findall(r'^TEXT (\d+),\d+,"2",0,1,1,"' + re.escape(code) + r'"\r?$', tspl, re.M)
    assert len(header) == (2 if kind == "identidad" else 4)
    assert len(foot) == (2 if kind == "identidad" else 4)
    modulus = 440 if kind == "retorno" else 10_000
    assert len(set(int(x) % modulus for x in header)) == 2
    assert len(set(int(x) % modulus for x in foot)) == 2
    expected_center = 224 if kind == "identidad" else 224
    assert min(map(int, header)) + len(code) * (16 if len(code) <= 23 else 12) // 2 == expected_center

    svg = ET.fromstring(render_sticker(unit, kind, "50x50", "svg"))
    ids = [node for node in svg.iter("{http://www.w3.org/2000/svg}text") if node.text == code]
    assert ids
    assert all(node.attrib.get("font-weight") == "700" for node in ids)


def test_human_fields_and_weight_copy_are_preserved_without_json_payload():
    unit = {**UNIT, "qr_value": '{"v":1,"label_id":"00000000-0000-4000-8000-000000000001"}'}
    tspl = render_sticker(unit, "pesaje", "50x50", "tspl", strict_qr=True)
    assert "Base de regadera" in tspl
    assert "Lila sólido" in tspl
    assert "Almacén de armado" in tspl
    assert "BRUTO/TARA" in tspl
    assert "9.300 / 1.500 kg" in tspl
    assert "PESO NETO" in tspl
    assert '"7.800 kg"' in tspl
    assert '{"v"' not in tspl


def test_code128_rejects_unrepresentable_or_overwide_identity():
    with pytest.raises(ValueError, match="Código de manga inválido"):
        render_sticker({**UNIT, "codigo": "OF000129-OT123456-M004\nPRINT 2"}, "identidad", "50x50", "tspl")
    with pytest.raises(ValueError, match="(excede el ancho|no cabe en la cabecera)"):
        render_sticker({**UNIT, "codigo": "INV-" + "A" * 44}, "identidad", "50x50", "tspl")


def test_repesaje_fifth_variant_remains_code128_and_two_up():
    unit = {"codigo": "OF000129-OT563-M004", "pieza": "TOLVA MINERO POWER", "color": "VERDE SÓLIDO", "bruto": "8.100", "tara": "0.100", "neto": "8.000"}
    tspl = render_sticker(unit, "repesaje", "50x50", "tspl", strict_qr=True)
    assert "QRCODE" not in tspl
    assert tspl.count('TEXT 72,16,"3"') == 1
    assert tspl.count('TEXT 512,16,"3"') == 1
    assert tspl.count("PRINT 1,1") == 1
    assert "BAR 102,272,2,64" in tspl
    assert '"BRUTO/TARA"' in tspl
    assert '"PESO NETO"' in tspl


def test_long_human_snapshots_keep_eight_identity_rows_and_seven_return_rows():
    identity = {
        "codigo": "INV-ROWS", "pieza": "A" * 27,
        "color": "B" * 81, "zona": "C" * 108,
    }
    retorno = {
        **identity, "codigo": "OF000129-OT123456-M004", "color": "B" * 54,
        "zona": "C" * 54, "neto": "2.125",
    }
    identity_tspl = render_sticker(identity, "identidad", "50x50", "tspl")
    retorno_tspl = render_sticker(retorno, "retorno", "50x50", "tspl")
    assert identity_tspl.count('TEXT 136,') == 8
    assert retorno_tspl.count('TEXT 576,') == 5
    assert {int(line.split(",")[1]) for line in identity_tspl.splitlines() if line.startswith("BAR ") and ",64" in line} == {272}
    assert {int(line.split(",")[1]) for line in retorno_tspl.splitlines() if line.startswith("BAR ") and ",64" in line} == {272}


@pytest.mark.parametrize("code", ["INV-123456789", "INV-1234567890"])
def test_code128_quiet_zone_is_symmetric_for_13_and_14_character_ids(code):
    unit = {**UNIT, "codigo": code}
    tspl = render_sticker(unit, "pesaje", "50x50", "tspl", strict_qr=True)
    for origin in (24, 464):
        bars = [bar for bar in bars_at(tspl, origin=origin) if origin <= bar[0] < origin + 400]
        module = gcd(*(bar[2] for bar in bars))
        left = min(x for x, _, _, _ in bars) - origin
        right = origin + 400 - max(x + width for x, _, width, _ in bars)
        assert abs(left - right) <= 1  # integer-dot centering when total width is odd
        assert left >= 10 * module + 3


@pytest.mark.parametrize("kind", ["identidad", "pesaje", "retorno"])
def test_dashed_frame_and_separator_match_svg_tspl_for_each_copy(kind):
    unit = UNIT if kind != "retorno" else {**UNIT, "neto": "2.125"}
    tspl = render_sticker(unit, kind, "50x50", "tspl")
    svg = ET.fromstring(render_sticker(unit, kind, "50x50", "svg"))
    copies = 1 if kind == "identidad" else 2
    bars = [tuple(map(int, match.groups())) for line in tspl.splitlines() if (match := re.match(r"BAR (\d+),(\d+),(\d+),(\d+)$", line))]
    for origin in ((24,) if copies == 1 else (24, 464)):
        local = [bar for bar in bars if origin <= bar[0] < origin + 400]
        assert len(local[:68]) == 68
        separators = [bar for bar in local[68:] if bar[3] == 2]
        assert len(separators) >= 3 * 16
    assert len([rect for rect in svg.iter("{http://www.w3.org/2000/svg}rect") if rect.attrib.get("data-role") == "frame"]) == 68 * copies
    assert len([rect for rect in svg.iter("{http://www.w3.org/2000/svg}rect") if rect.attrib.get("data-role") == "separator"]) >= 3 * 16 * copies


def test_fields_are_sanitized_and_invalid_format_or_weights_fail_closed():
    injected = render_sticker({**UNIT, "pieza": 'Pieza"\nPRINT 7,1'}, "pesaje", "50x50", "tspl")
    assert not re.search(r"^PRINT 7,1$", injected, re.M)
    with pytest.raises(ValueError, match="Formato"):
        render_sticker(UNIT, "pesaje", "A4", "tspl")
    with pytest.raises(ValueError, match="Primero registre"):
        render_sticker({**UNIT, "neto": None}, "pesaje", "50x50", "tspl")
    with pytest.raises(ValueError, match="Primero registre"):
        render_sticker({**UNIT, "neto": None}, "retorno", "50x50", "tspl")


def test_optional_date_and_shift_are_emitted_only_when_snapshot_has_them():
    dated = render_sticker({**UNIT, "fecha": "2026-11-25T10:00:00Z", "turno": "Día"}, "identidad", "50x50", "tspl")
    assert "FECHA/TURNO" in dated and "25/11/2026 · Día" in dated
    undated = render_sticker(UNIT, "identidad", "50x50", "tspl")
    assert "FECHA/TURNO" not in undated


def test_dense_snapshot_fails_closed_before_text_can_reach_barcode_band():
    dense = {
        "codigo": "INV-DENSE",
        "pieza": "P" * 31,
        "color": "C" * 93,
        "zona": "Z" * 124,
        "fecha": "2026-11-26",
        "turno": "Noche",
    }
    with pytest.raises(ValueError, match="detalle excede"):
        render_sticker(dense, "identidad", "50x50", "tspl")


def test_e2_bands_share_piece_operational_rows_and_keep_weight_value_right_aligned():
    unit = {
        **UNIT,
        "fecha": "2026-11-25T10:00:00Z",
        "turno": "Día",
    }
    tspl = render_sticker(unit, "pesaje", "50x50", "tspl")
    lines = tspl.splitlines()

    # E1's visual language: secondary labels identify the dense rows, while
    # the primary net value is isolated and aligned to the right edge.
    assert '"PIEZA"' in tspl
    assert '"COLOR"' in tspl
    assert '"FECHA/TURNO"' in tspl
    assert '"BRUTO/TARA"' in tspl
    assert '"PESO NETO"' in tspl
    net_values = [line for line in lines if '"7.800 kg"' in line]
    expected_starts = [origin + 400 - 12 - len("7.800 kg") * 16 for origin in (24, 464)]
    assert [int(line.split()[1].split(",")[0]) for line in net_values] == [
        start + offset for start in expected_starts for offset in (0, 1)
    ]
    assert all('"3",0,1,1,"7.800 kg"' in line for line in net_values)
    assert all(int(line.split(",")[1]) > 200 for line in net_values)


def test_e2_internal_rules_and_barcode_foot_are_shared_between_all_four_labels():
    samples = [
        ("identidad", {**UNIT, "codigo": "INV-000123"}),
        ("identidad", {**UNIT, "codigo": "UNION-000123", "es_union": True}),
        ("pesaje", {**UNIT, "codigo": "INV-000123"}),
        ("retorno", {**UNIT, "codigo": "OF000129-OT563-M004", "neto": "2.125"}),
    ]
    barcode_ys = set()
    foot_ys = set()
    for kind, unit in samples:
        tspl = render_sticker(unit, kind, "50x50", "tspl")
        barcode_lines = [line for line in tspl.splitlines() if line.startswith("BAR ") and line.endswith(",64")]
        barcode_ys.update(int(line.split(",")[1]) for line in barcode_lines)
        foot_ys.update(
            int(line.split(",")[1])
            for line in tspl.splitlines()
            if line.startswith("TEXT ") and f'"{unit["codigo"]}"' in line
            and int(line.split(",")[1]) > 300
        )
        # Frame and every internal separator are represented as dashed BARs;
        # a solid horizontal rule must not be introduced by the redesign.
        assert 'BAR ' in tspl
        assert 'BAR 34,264,16,2' in tspl
    assert barcode_ys == {272}
    assert foot_ys == {338}


def test_e2_vertical_frame_margin_matches_the_measured_e1_400px_reference():
    tspl = render_sticker({**UNIT, "codigo": "OF000129-OT563-M004"}, "retorno", "50x50", "tspl")
    frame = [
        tuple(map(int, match.groups()))
        for line in tspl.splitlines()
        if (match := re.match(r"BAR (\d+),(\d+),(\d+),(\d+)$", line))
    ]
    # E1 rows 02–06 have a measured outer ink box of y=9..390 in their
    # native 400x400 raster.  E2 must keep that margin without moving the
    # barcode or human-readable ID out of the adhesive.
    horizontal_frame = [bar for bar in frame if bar[2] in range(13, 17) and bar[3] == 2]
    assert min(y for _x, y, _width, _height in horizontal_frame) == 9
    assert max(y + height - 1 for _x, y, _width, height in horizontal_frame) == 390

    reverse = [
        tuple(map(int, match.groups()))
        for line in tspl.splitlines()
        if (match := re.match(r"REVERSE (\d+),(\d+),(\d+),(\d+)$", line))
    ]
    assert reverse
    assert all(y + height - 1 <= 386 for _x, y, _width, height in reverse)
    assert all(
        (x, width) in ((34, 380), (474, 380))
        for x, _y, width, _height in reverse
    )

    barcode = [bar for bar in frame if bar[3] == 64]
    assert barcode and all(y == 272 and y + height <= 336 for _x, y, _width, height in barcode)
    assert any(line.startswith('TEXT 110,338,"2"') for line in tspl.splitlines())
    assert 338 + 20 <= 359  # One white dot remains after the ID glyph band.


@pytest.mark.parametrize(
    "kind, unit, document_type, copies",
    [
        ("identidad", {**UNIT, "codigo": "INV-000123"}, "MANGA HUÉRFANA", 1),
        ("identidad", {**UNIT, "codigo": "UNION-000123", "es_union": True}, "UNIÓN DE MANGAS", 1),
        ("identidad", {**UNIT, "codigo": "INV-RESERVADA", "estado": "RESERVADA"}, "IDENTIDAD DE MANGA", 1),
        ("pesaje", {**UNIT, "codigo": "INV-000123"}, "PESAJE DE INVENTARIO", 2),
        ("retorno", {**UNIT, "codigo": "OF000129-OT563-M004", "neto": "2.125"}, "RETORNO DE ARMADO", 2),
        ("repesaje", {**UNIT, "codigo": "OF000129-OT563-M004"}, "REPESAJE DE INVENTARIO", 2),
    ],
)
def test_document_type_is_white_on_black_footer_without_covering_barcode_or_id(
    kind, unit, document_type, copies
):
    tspl = render_sticker(unit, kind, "50x50", "tspl", strict_qr=True)
    svg = ET.fromstring(render_sticker(unit, kind, "50x50", "svg", strict_qr=True))

    reverse = [
        tuple(map(int, match.groups()))
        for line in tspl.splitlines()
        if (match := re.match(r"REVERSE (\d+),(\d+),(\d+),(\d+)$", line))
    ]
    assert len(reverse) == copies
    for reverse_origin, y, width, height in reverse:
        assert reverse_origin in ((34,) if copies == 1 else (34, 474))
        assert (y, width, height) == (360, 380, 27)
    document_text_indices = [
        index for index, line in enumerate(tspl.splitlines())
        if line.startswith("TEXT ") and ',364,"2",0,1,1,"' in line and f'"{document_type}"' in line
    ]
    reverse_indices = [
        index for index, line in enumerate(tspl.splitlines()) if line.startswith("REVERSE ")
    ]
    assert len(document_text_indices) == copies * 2
    assert tspl.count(f'"{document_type}"') == copies * 2
    for copy_index, reverse_index in enumerate(reverse_indices):
        previous_reverse = reverse_indices[copy_index - 1] if copy_index else -1
        assert [
            text_index for text_index in document_text_indices
            if previous_reverse < text_index < reverse_index
        ] == document_text_indices[copy_index * 2 : copy_index * 2 + 2]

    footer_rects = [
        node for node in svg.iter("{http://www.w3.org/2000/svg}rect")
        if node.attrib.get("data-role") == "document-footer"
    ]
    assert len(footer_rects) == copies
    footer_texts = [
        node for node in svg.iter("{http://www.w3.org/2000/svg}text")
        if node.text == document_type and int(node.attrib["y"]) >= 370
    ]
    assert len(footer_texts) == copies
    assert all(node.attrib.get("fill") == "white" for node in footer_texts)
    assert all(node.attrib.get("font-size") == "20" for node in footer_texts)

    # Code128 remains in its own 64-dot scan band and the literal ID stays
    # below it, outside the reversed document-type footer.
    barcode_lines = [line for line in tspl.splitlines() if line.startswith("BAR ") and line.endswith(",64")]
    assert barcode_lines
    assert all(int(line.split(",")[1]) in {250, 272} for line in barcode_lines)
    assert all(int(line.split(",")[1]) + 64 <= 336 for line in barcode_lines)
    assert any(f'"{unit["codigo"]}"' in line and int(line.split(",")[1]) in {333, 338} for line in tspl.splitlines() if line.startswith("TEXT "))
