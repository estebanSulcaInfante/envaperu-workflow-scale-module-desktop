import re
import json
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
import qrcode

from mesa_inventory_sticker import render_sticker
from qr_contract import compact_qr_value, pilot_label_id


UNIT = dict(codigo="INV-000123", pieza="Base de regadera", color="Lila sólido",
            zona="Almacén de armado – 3.er piso", bruto="9.300", tara="1.500", neto="7.800")


def productive_tspl_quoted(value):
    """Byte contract copied from productive scm_prelabel_service._tspl_quoted."""
    return (
        str(value or "")
        .replace("\\", "\\\\")
        .replace('"', '\\[\"]')
    )


@pytest.mark.parametrize("kind", ["identidad", "pesaje"])
def test_job_and_preview_identify_the_same_manga(kind):
    media = "50x50"
    tspl = render_sticker(UNIT, kind, media, "tspl")
    svg = ET.fromstring(render_sticker(UNIT, kind, media, "svg"))
    assert tspl.startswith("SIZE 109 mm, 50 mm\r\n")
    assert tspl.count("PRINT 1,1") == 1
    qr_value = compact_qr_value(pilot_label_id("mesa-inventory", UNIT["codigo"]))
    assert re.search(r'^QRCODE .*' + re.escape(productive_tspl_quoted(qr_value)) + r'"\r?$', tspl, re.M)
    assert svg.attrib["width"] == ("50mm" if kind == "identidad" else "109mm")
    assert svg.attrib["height"] == "50mm"
    expected_copies = 1 if kind == "identidad" else 2
    assert tspl.count('QRCODE ') == expected_copies
    assert len(re.findall(r'^QRCODE .*' + re.escape(productive_tspl_quoted(qr_value)) + r'"\r?$', tspl, re.M)) == expected_copies
    assert "INV-000123" in "".join(svg.itertext())
    assert ("7.800" in tspl) == (kind == "pesaje")
    assert ("7.800" in "".join(svg.itertext())) == (kind == "pesaje")


def test_unweighed_and_unknown_media_or_code():
    for unit, kind, media in [({"codigo": "INV-12"}, "pesaje", "50x50"),
                             (UNIT, "pesaje", "A4"),
                             ({**UNIT, "codigo": 'INV-1"\nPRINT 2'}, "identidad", "50x50")]:
        with pytest.raises(ValueError):
            render_sticker(unit, kind, media, "tspl")
    tspl = render_sticker({**UNIT, "pieza": 'ABC"\r\nPRINT 5,1'}, "pesaje", "50x50", "tspl")
    assert not re.search(r'^PRINT 5', tspl, re.M)


@pytest.mark.parametrize("kind", ["identidad", "pesaje", "retorno"])
def test_mesa_stickers_have_no_company_brand_and_a_dashed_content_separator(kind):
    unit = UNIT if kind != "retorno" else {**UNIT, "neto": "2.125"}
    tspl = render_sticker(unit, kind, "50x50", "tspl")
    svg = ET.fromstring(render_sticker(unit, kind, "50x50", "svg"))

    assert "ENVAPERU S.A.C." not in tspl
    assert "ENVAPERU S.A.C." not in "".join(svg.itertext())
    separator_bars = [
        tuple(map(int, re.match(r"BAR (\d+),(\d+),(\d+),(\d+)$", line).groups()))
        for line in tspl.splitlines()
        if line.startswith("BAR ") and int(line.split(",")[1]) == 68
    ]
    expected_copies = 1 if kind == "identidad" else 2
    assert len(separator_bars) == 16 * expected_copies
    assert all(height == 2 for _, _, _, height in separator_bars)
    separator_rects = [
        rect for rect in svg.iter("{http://www.w3.org/2000/svg}rect")
        if rect.attrib.get("data-role") == "separator"
    ]
    assert len(separator_rects) == len(separator_bars)


@pytest.mark.parametrize("code", ["INV-000123", "INV-MESA-001", "INV-MESA-31ACB790FE84"])
def test_orphan_identity_title_is_centered_in_print_and_preview(code):
    unit = {**UNIT, "codigo": code}
    title = "MANGA HUÉRFANA"
    tspl = render_sticker(unit, "identidad", "50x50", "tspl")
    x = int(re.search(r'^TEXT (\d+),40,"2",0,1,1,"MANGA HUÉRFANA"', tspl, re.M)[1])
    assert x - 24 + len(title) * 12 / 2 == 200
    svg = ET.fromstring(render_sticker(unit, "identidad", "50x50", "svg"))
    heading = next(t for t in svg.iter("{http://www.w3.org/2000/svg}text") if t.text == title)
    assert (heading.get("x"), heading.get("text-anchor")) == ("200", "middle")


def test_existing_production_bag_does_not_get_orphan_title():
    tspl = render_sticker({**UNIT, "codigo": "OF000001-OT0002-M003"}, "identidad", "50x50", "tspl")
    assert '"IDENTIDAD DE MANGA"' in tspl


def test_union_identity_uses_union_title():
    unit = {**UNIT, "codigo": "UNION-001"}
    tspl = render_sticker(unit, "identidad", "50x50", "tspl")
    svg = render_sticker(unit, "identidad", "50x50", "svg")
    assert "UNIÓN DE MANGAS" in tspl
    assert "IDENTIDAD DE MANGA" not in tspl
    assert "UNIÓN DE MANGAS" in svg


def test_union_return_keeps_return_title():
    unit = {**UNIT, "codigo": "UNION-001", "neto": "2.125"}
    tspl = render_sticker(unit, "retorno", "50x50", "tspl")
    assert "RETORNO DE ARMADO" in tspl
    assert "UNIÓN DE MANGAS" not in tspl


def test_prenumbered_identity_is_two_up_without_invented_measurements():
    job = render_sticker({"codigo": "INV-001"}, "identidad", "50x50", "tspl")
    preview = ET.fromstring(render_sticker({"codigo": "INV-001"}, "identidad", "50x50", "svg"))
    assert preview.attrib["viewBox"] == "24 0 400 400"
    assert preview.attrib["width"] == "50mm"
    assert preview.attrib["height"] == "50mm"
    assert job.count("QRCODE ") == 1
    qr_value = compact_qr_value(pilot_label_id("mesa-inventory", "INV-001"))
    assert len(re.findall(r'^QRCODE .*' + re.escape(productive_tspl_quoted(qr_value)) + r'"\r?$', job, re.M)) == 1
    assert "Neto" not in job and " kg" not in job and "None" not in job
    for x, y in re.findall(r"^(?:TEXT|QRCODE) (\d+),(\d+)", job, re.M):
        assert 24 <= int(x) < 424 and 0 <= int(y) < 400


def test_return_2up_uses_only_the_confirmed_net_weight():
    job = render_sticker({"codigo": "RET-001", "pieza": "Tapa", "color": "Azul", "neto": "2.125"}, "retorno", "50x50", "tspl")
    assert job.count("QRCODE ") == 2
    assert job.count("PRINT 1,1") == 1
    assert job.count("Neto 2.125 kg") == 2
    assert "Bruto" not in job and "Tara" not in job


def test_operational_stickers_use_compact_central_qr_and_keep_human_code():
    label_id = str(uuid4())
    qr_value = json.dumps({"v": 1, "label_id": label_id}, separators=(",", ":"))
    unit = {**UNIT, "qr_value": qr_value}
    for kind in ("identidad", "pesaje"):
        job = render_sticker(unit, kind, "50x50", "tspl")
        qr_lines = [line for line in job.splitlines() if line.startswith("QRCODE ")]
        assert qr_lines
        for line in qr_lines:
            escaped = line.rsplit(',"', 1)[1][:-1]
            assert escaped == productive_tspl_quoted(qr_value)
            assert '\\"' not in escaped
        assert all(f'"{UNIT["codigo"]}"' not in line for line in qr_lines)
        assert job.count(UNIT["codigo"]) >= 1


def test_svg_qr_matrix_roundtrips_to_the_same_contract_as_tspl():
    label_id = str(uuid4())
    qr_value = json.dumps({"v": 1, "label_id": label_id}, separators=(",", ":"))
    unit = {**UNIT, "qr_value": qr_value}
    job = render_sticker(unit, "pesaje", "50x50", "tspl")
    svg = ET.fromstring(render_sticker(unit, "pesaje", "50x50", "svg"))
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    qr.add_data(qr_value)
    qr.make()
    matrix = qr.get_matrix()
    cell = 3 if len(qr_value) > 32 else 4
    path = svg.find("{http://www.w3.org/2000/svg}g/{http://www.w3.org/2000/svg}path")
    assert path is not None
    dark_cells = {
        (int(match.group(1)), int(match.group(2)))
        for match in re.finditer(r"M(\d+) (\d+)h\d+v\d+h-\d+z", path.attrib["d"])
    }
    x0, y0 = min(x for x, _ in dark_cells), min(y for _, y in dark_cells)
    expected_cells = {
        (x0 + col * cell, y0 + row * cell)
        for row, cells in enumerate(matrix)
        for col, dark in enumerate(cells)
        if dark
    }
    assert dark_cells == expected_cells
    assert len(re.findall(r'^QRCODE .*' + re.escape(productive_tspl_quoted(qr_value)) + r'"\r?$', job, re.M)) == 2


@pytest.mark.parametrize("kind", ["identidad", "pesaje", "retorno"])
def test_all_sticker_kinds_use_productive_tspl_qr_bytes(kind):
    unit = UNIT if kind != "retorno" else {**UNIT, "neto": "2.125"}
    job = render_sticker(unit, kind, "50x50", "tspl")
    qr_value = compact_qr_value(pilot_label_id("mesa-inventory", unit["codigo"]))
    encoded = productive_tspl_quoted(qr_value)
    qr_lines = [line for line in job.splitlines() if line.startswith("QRCODE ")]

    assert len(qr_lines) == (1 if kind == "identidad" else 2)
    assert all(line.endswith(f'"{encoded}"') for line in qr_lines)
    # The old Python/JSON-style escaping produced invalid TE200 QR bytes.
    assert all('\\"' not in line for line in qr_lines)
    assert all('\\[\"]' in line for line in qr_lines)


def test_fixed_te200_qr_bytes_match_productive_e1_contract_for_all_2up_classes():
    qr_value = '{"label_id":"00000000-0000-4000-8000-000000000322","v":1}'
    expected_qr_bytes = r'{\["]label_id\["]:\["]00000000-0000-4000-8000-000000000322\["],\["]v\["]:1}'
    unit = {**UNIT, "qr_value": qr_value, "label_id": "00000000-0000-4000-8000-000000000322"}

    for kind in ("identidad", "pesaje", "retorno"):
        job = render_sticker(unit, kind, "50x50", "tspl")
        qr_lines = [line for line in job.splitlines() if line.startswith("QRCODE ")]
        assert len(qr_lines) == (1 if kind == "identidad" else 2)
        assert expected_qr_bytes.encode("ascii") in job.encode("utf-8")
        assert all(line.endswith(f'"{expected_qr_bytes}"') for line in qr_lines)


def test_qr_is_below_long_wrapped_content_with_four_module_quiet_gap():
    unit = {
        **UNIT,
        "pieza": "Pieza de polipropileno reforzado color crema",
        "color": "Azul ultramarino perlado mate",
        "zona": "Almacén de armado - tercer piso, pasillo norte",
    }

    for kind in ("identidad", "pesaje", "retorno"):
        job = render_sticker(unit, kind, "50x50", "tspl")
        qr_lines = [line for line in job.splitlines() if line.startswith("QRCODE ")]
        text_lines = [line for line in job.splitlines() if line.startswith("TEXT ")]
        assert len(qr_lines) == (1 if kind == "identidad" else 2)
        for qr_line in qr_lines:
            match = re.match(r"QRCODE (\d+),(\d+),M,(\d+),", qr_line)
            assert match is not None
            qr_x, qr_y, cell = map(int, match.groups())
            copy_text_end = [
                int(text_match.group(2)) + (20 * int(text_match.group(3)))
                for text_line in text_lines
                for text_match in [re.match(r"TEXT (\d+),(\d+),\"2\",0,(\d+),(\d+),", text_line)]
                if text_match is not None
                if qr_x - 400 < int(text_match.group(1)) < qr_x + 400
            ]
            assert copy_text_end
            assert max(copy_text_end) + (4 * cell) <= qr_y

        svg = ET.fromstring(render_sticker(unit, kind, "50x50", "svg"))
        paths = svg.findall("{http://www.w3.org/2000/svg}g/{http://www.w3.org/2000/svg}path")
        assert len(paths) == len(qr_lines)
        for path in paths:
            y_values = [int(match.group(2)) for match in re.finditer(r"M(\d+) (\d+)", path.attrib["d"])]
            assert y_values
            assert min(y_values) == int(re.match(r"QRCODE \d+,(\d+),", qr_lines[paths.index(path)]).group(1))


def test_central_sticker_without_qr_value_is_rejected():
    with pytest.raises(ValueError, match="qr_value"):
        render_sticker(UNIT, "identidad", "50x50", "tspl", strict_qr=True)


@pytest.mark.parametrize("kind,origins", [
    ("identidad", (24,)),
    ("pesaje", (24, 464)),
    ("retorno", (24, 464)),
])
def test_mesa_labels_use_the_same_dashed_frame_geometry_in_tspl_and_svg(kind, origins):
    unit = UNIT if kind != "retorno" else {**UNIT, "neto": "2.125"}
    job = render_sticker(unit, kind, "50x50", "tspl")
    svg = ET.fromstring(render_sticker(unit, kind, "50x50", "svg"))

    bars = [
        tuple(map(int, re.match(r"BAR (\d+),(\d+),(\d+),(\d+)$", line).groups()))
        for line in job.splitlines()
        if line.startswith("BAR ")
    ]
    frame_bars = [bar for bar in bars if bar[1] != 68]
    assert len(bars) == 84 * len(origins)
    for copy_index, origin in enumerate(origins):
        local = bars[copy_index * 84:copy_index * 84 + 68]
        assert local[0:4] == [
            (origin + 1, 2, 16, 2),
            (origin + 1, 397, 16, 2),
            (origin + 25, 2, 16, 2),
            (origin + 25, 397, 16, 2),
        ]
        assert local[34:38] == [
            (origin + 1, 2, 2, 16),
            (origin + 397, 2, 2, 16),
            (origin + 1, 26, 2, 16),
            (origin + 397, 26, 2, 16),
        ]
        assert local[-2:] == [
            (origin + 1, 386, 2, 12),
            (origin + 397, 386, 2, 12),
        ]

    frame_rects = [
        rect for rect in svg.iter("{http://www.w3.org/2000/svg}rect")
        if rect.attrib.get("data-role") == "frame"
    ]
    svg_segments = [
        (origin + int(rect.attrib["x"]), int(rect.attrib["y"]),
         int(rect.attrib["width"]), int(rect.attrib["height"]))
        for origin, group in zip(origins, svg.findall("{http://www.w3.org/2000/svg}g"))
        for rect in group.findall("{http://www.w3.org/2000/svg}rect")
        if rect.attrib.get("data-role") == "frame"
    ]
    assert len(frame_rects) == 68 * len(origins)
    separator_rects = [
        rect for rect in svg.iter("{http://www.w3.org/2000/svg}rect")
        if rect.attrib.get("data-role") == "separator"
    ]
    assert len(separator_rects) == 16 * len(origins)
    assert svg_segments == frame_bars


@pytest.mark.parametrize("kind", ["identidad", "pesaje", "retorno"])
def test_dashed_frame_preserves_long_mesa_label_layout(kind):
    long_unit = {
        **UNIT,
        "pieza": "A" * 27,
        "color": "B" * 54,
        "zona": "C" * 81,
    }
    if kind == "retorno":
        long_unit = {**long_unit, "neto": "2.125"}

    tspl = render_sticker(long_unit, kind, "50x50", "tspl")
    svg = ET.fromstring(render_sticker(long_unit, kind, "50x50", "svg"))
    assert tspl.count("QRCODE ") == (1 if kind == "identidad" else 2)
    assert "C" * 27 in tspl
    assert "C" * 27 in "".join(svg.itertext())


def test_dashed_frame_preserves_eight_identity_and_seven_return_rows():
    eight_rows = {
        "codigo": "INV-ROWS",
        "pieza": "A" * 27,
        "color": "B" * 81,
        "zona": "C" * 108,
    }
    seven_rows = {
        **UNIT,
        "pieza": "A" * 27,
        "color": "B" * 54,
        "zona": "C" * 81,
        "neto": "2.125",
    }
    assert render_sticker(eight_rows, "identidad", "50x50", "tspl").count("QRCODE ") == 1
    assert render_sticker(seven_rows, "retorno", "50x50", "tspl").count("QRCODE ") == 2


@pytest.mark.parametrize("kind", ["identidad", "pesaje", "retorno"])
def test_qr_keeps_four_module_reserve_before_lower_frame(kind):
    unit = UNIT if kind != "retorno" else {**UNIT, "neto": "2.125"}
    job = render_sticker(unit, kind, "50x50", "tspl")
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    qr.add_data(compact_qr_value(pilot_label_id("mesa-inventory", UNIT["codigo"])))
    qr.make()
    cell = 3 if len(compact_qr_value(pilot_label_id("mesa-inventory", UNIT["codigo"]))) > 32 else 4
    qr_size = len(qr.get_matrix()) * cell
    qr_lines = [line for line in job.splitlines() if line.startswith("QRCODE ")]
    lower_frame_y = min(
        int(match.group(2))
        for line in job.splitlines()
        if line.startswith("BAR ")
        for match in [re.match(r"BAR (\d+),(\d+),(\d+),(\d+)$", line)]
        if match is not None and int(match.group(2)) == 397
    )
    for qr_line in qr_lines:
        qr_y = int(re.match(r"QRCODE (\d+),(\d+),", qr_line).group(2))
        assert qr_y + qr_size + (4 * cell) <= lower_frame_y
