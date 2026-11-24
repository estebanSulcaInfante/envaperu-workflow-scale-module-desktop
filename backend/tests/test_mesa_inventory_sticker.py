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


@pytest.mark.parametrize("kind", ["identidad", "pesaje"])
def test_job_and_preview_identify_the_same_manga(kind):
    media = "50x50"
    tspl = render_sticker(UNIT, kind, media, "tspl")
    svg = ET.fromstring(render_sticker(UNIT, kind, media, "svg"))
    assert tspl.startswith("SIZE 109 mm, 50 mm\r\n")
    assert tspl.count("PRINT 1,1") == 1
    qr_value = compact_qr_value(pilot_label_id("mesa-inventory", UNIT["codigo"]))
    assert re.search(r'^QRCODE .*' + re.escape(qr_value.replace('"', '\\"')) + r'"\r?$', tspl, re.M)
    assert svg.attrib["width"] == ("50mm" if kind == "identidad" else "109mm")
    assert svg.attrib["height"] == "50mm"
    expected_copies = 1 if kind == "identidad" else 2
    assert tspl.count('QRCODE ') == expected_copies
    assert len(re.findall(r'^QRCODE .*' + re.escape(qr_value.replace('"', '\\"')) + r'"\r?$', tspl, re.M)) == expected_copies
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


def test_prenumbered_identity_is_two_up_without_invented_measurements():
    job = render_sticker({"codigo": "INV-001"}, "identidad", "50x50", "tspl")
    preview = ET.fromstring(render_sticker({"codigo": "INV-001"}, "identidad", "50x50", "svg"))
    assert preview.attrib["viewBox"] == "24 0 400 400"
    assert preview.attrib["width"] == "50mm"
    assert preview.attrib["height"] == "50mm"
    assert job.count("QRCODE ") == 1
    qr_value = compact_qr_value(pilot_label_id("mesa-inventory", "INV-001"))
    assert len(re.findall(r'^QRCODE .*' + re.escape(qr_value.replace('"', '\\"')) + r'"\r?$', job, re.M)) == 1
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
            assert escaped.replace('\\"', '"').replace('\\\\', '\\') == qr_value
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
    assert len(re.findall(r'^QRCODE .*' + re.escape(qr_value.replace('"', '\\"')) + r'"\r?$', job, re.M)) == 2


def test_central_sticker_without_qr_value_is_rejected():
    with pytest.raises(ValueError, match="qr_value"):
        render_sticker(UNIT, "identidad", "50x50", "tspl", strict_qr=True)
