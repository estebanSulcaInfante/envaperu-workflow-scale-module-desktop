from datetime import datetime, timezone
import hashlib
import json
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest

from app.services.scm_prelabel_service import ScmPrelabelService
from app.services.scm_post_reprint_service import PostReprintRenderer


CODE = "OF000129-OT563-M004"


def _assert_measured_width(svg, text, max_width):
    root = ET.fromstring(svg)
    for node in root.iter():
        if "".join(node.itertext()) != text:
            continue
        size = int(float((node.get("font-size") or "14px").removesuffix("px")))
        from PIL import ImageFont
        font_name = {
            "bold": "C:/Windows/Fonts/ARIALBD.TTF",
            "regular": "C:/Windows/Fonts/ARIAL.TTF",
        }.get(node.get("data-font-role"), "C:/Windows/Fonts/ARIALNB.TTF")
        font = ImageFont.truetype(font_name, size)
        measured = font.getlength(text)
        forced = float(node.get("textLength") or measured)
        assert min(measured, forced) <= max_width + 1
        return
    raise AssertionError(f"Texto no encontrado: {text}")


def _payload(version, **extra):
    payload = {
        "template": {"version": version, "layout": "E1_ARIAL_NARROW_BOLD"},
        "codigo_manga": CODE,
        "of_ot": "OF-000129 - OT-000563",
        "fecha_ot": "24/11/2026",
        "maquinista": "MUESTRA",
        "operador": "Carlos García",
        "maquina": "HT-380 A",
        "turno": "DÍA",
        "pieza": "TOLVA MINERO POWER",
        "pieza_color": "TOLVA MINERO POWER (PC-001)",
        "color": "VERDE SÓLIDO",
        "tipo_manga": "NORMAL",
        "kg_estimados": "4.896",
        "qr": {"v": 1, "label_id": "label-e1", "label_type": "PREPESAJE"},
    }
    payload.update(extra)
    return payload


def _label(payload):
    return {"payload": payload, "payload_hash": "a" * 64}


def test_e1_preetiqueta_usa_codigo_completo_y_fuente_arial(monkeypatch):
    payload = _payload("PREPESAJE_TSPL_6", correlativo="004")
    calls = []
    monkeypatch.setattr(
        "plant_label_graphics.svg_commands",
        lambda svg, x: calls.append((svg, x)) or f"BAR {x},0,400,400",
    )
    tspl = ScmPrelabelService().generate_tspl(
        {"labels": [_label(payload)]},
        printed_at=datetime(2026, 11, 24, 17, 38, tzinfo=timezone.utc),
    )
    assert len(calls) == 1
    svg, x = calls[0]
    assert x == 24
    assert "font-family=\"Arial\"" in svg
    assert 'font-stretch="condensed"' in svg
    assert 'font-weight="700"' in svg
    assert CODE in svg
    assert "QRCODE" not in tspl


@pytest.mark.parametrize(
    ("version", "document_type", "expected_footer"),
    [
        ("CONTROL_PESO_TSPL_3", "CONTROL_PESO", "MANGA ABIERTA"),
        ("POSTPESAJE_TSPL_6", "POSTPESAJE", "MANGA CERRADA"),
    ],
)
def test_e1_comprobantes_usan_svg_interno_y_pie_operativo(
    monkeypatch, version, document_type, expected_footer
):
    payload = _payload(
        version,
        document_type=document_type,
        maquinista="Said Villamizar",
        ot_cierre="OT-000701",
        peso_neto_real_kg="6.100",
        aporte_desde_control_anterior_kg="1.200",
        peso_fabricado_teorico_kg="6.000",
        cantidad_confirmada_un="100",
        fuente_cantidad="PLAN_CONFIRMADO_POR_PESAJE",
    )
    if document_type == "CONTROL_PESO":
        payload.update(control_type="AVANCE_KG", cantidad_acumulada_un="80")
    calls = []
    monkeypatch.setattr(
        "plant_label_graphics.svg_commands",
        lambda svg, x: calls.append((svg, x)) or f"BAR {x},1,398,398",
    )
    tspl = ScmPrelabelService().generate_tspl({"labels": [_label(payload)]})
    assert calls
    svg = calls[0][0]
    assert expected_footer in svg
    fields = [node.text for node in ET.fromstring(svg).iter() if node.tag.endswith("text")]
    assert "Said Villamizar" in fields
    assert CODE in fields
    assert "Maquinista:" not in svg
    assert payload["ot_cierre"] not in svg
    assert 'font-family="Arial"' in svg
    assert 'font-stretch="condensed"' in svg
    assert 'font-weight="700"' in svg
    if document_type == "CONTROL_PESO":
        assert "AVANCE EN KG" not in svg
        assert "80 UN" not in svg
    else:
        assert "PESO NETO" in svg
        assert "6,10 kg" in svg
    assert "BAR 24,1,398,398" in tspl


def test_e1_cierre_kg_no_inventa_unidades(monkeypatch):
    payload = _payload(
        "POSTPESAJE_TSPL_6",
        document_type="POSTPESAJE",
        unidad_medida="KG",
        peso_neto_real_kg="6.100",
        aporte_desde_control_anterior_kg="1.200",
    )
    calls = []
    monkeypatch.setattr(
        "plant_label_graphics.svg_commands",
        lambda svg, x: calls.append(svg) or "BAR 24,0,400,400",
    )
    ScmPrelabelService().generate_tspl({"labels": [_label(payload)]})
    assert calls and " UN" not in calls[0]


def test_e1_cierre_variante_catalogo_conserva_snapshot_completo(monkeypatch):
    payload = _payload(
        "POSTPESAJE_TSPL_6",
        document_type="POSTPESAJE",
        peso_neto_real_kg="6.100",
        identidad_producto={
            "version": 1,
            "mode": "CATALOG_SNAPSHOT",
            "captured_at": "2026-11-24T12:00:00Z",
            "pieza": {"id": "pz-1", "nombre": "TOLVA MINERO POWER", "version": 1},
            "color": {"nombre": "VERDE SÓLIDO", "source": "MANGA_SNAPSHOT"},
            "variante": {
                "sku": "SKU-1",
                "nombre": "REGADERA PLAYA CHICA",
                "catalog_version": "1",
                "source": "MANGA_SNAPSHOT",
            },
            "provenance": {"fixture": "e1"},
        },
    )
    calls = []
    monkeypatch.setattr(
        "plant_label_graphics.svg_commands",
        lambda svg, x: calls.append(svg) or "BAR 24,0,400,400",
    )
    ScmPrelabelService().generate_tspl({"labels": [_label(payload)]})
    assert calls and "VARIANTE" in calls[0]
    assert "REGADERA PLAYA CHICA" in calls[0]
    assert 'x="99" y="184"' in calls[0]


def test_e1_cierre_usa_ot_efectiva_y_fecha_de_pesado(monkeypatch):
    payload = _payload(
        "POSTPESAJE_TSPL_6",
        document_type="POSTPESAJE",
        maquina="OT ORIGINAL NO USAR",
        turno="TURNO ORIGINAL NO USAR",
        pesada_at="2026-11-23T04:58:10+00:00",
        current_ot={
            "maquina_nombre_snapshot": "HT-380 EFECTIVA",
            "turno": "NOCHE",
        },
        peso_neto_real_kg="6.100",
    )
    calls = []
    monkeypatch.setattr(
        "plant_label_graphics.svg_commands",
        lambda svg, x: calls.append(svg) or "BAR 24,0,400,400",
    )
    ScmPrelabelService().generate_tspl(
        {"labels": [_label(payload)]},
        printed_at=datetime(2026, 11, 24, 17, 38, tzinfo=timezone.utc),
    )
    assert calls
    assert "HT-380 EFECTIVA" in calls[0]
    assert "NOCHE" in calls[0]
    assert "OT ORIGINAL NO USAR" not in calls[0]
    assert "22/11/2026 - 23:58" in calls[0]
    assert "Hora:" not in calls[0]
    assert "12:38" not in calls[0]


@pytest.mark.parametrize("weighed_at", [None, "", "ilegible", "2026-11-24", "2026-11-24T10:00:00"])
def test_control_sin_instante_de_pesaje_no_toma_fechas_de_otros_eventos(weighed_at):
    payload = _payload("CONTROL_PESO_TSPL_3", pesada_at=weighed_at, hora="09:34",
                       generated_at="2026-11-24T17:38:00Z", peso_neto_real_kg="4.900")
    svg = ScmPrelabelService()._e1_svg(payload, "CONTROL_PESO", "25/11/2026 19:00")
    fields = [node.text for node in ET.fromstring(svg).iter() if node.tag.endswith("text")]
    assert "—" in fields
    assert all(time not in svg for time in ("09:34", "19:00", "17:38", "Hora:"))


def test_post6_reprint_is_authorized_without_changing_post5_history(monkeypatch):
    payload = _payload(
        "POSTPESAJE_TSPL_6",
        document_type="POSTPESAJE",
        peso_neto_real_kg="6.100",
        pesada_at="2026-11-23T10:21:49-05:00",
    )
    payload.pop("qr")
    item = {
        "copy_job_id": str(uuid4()),
        "job_kind": "POSTPESAJE_COPY",
        "renderer_version": PostReprintRenderer.VERSION,
        "copias": 1,
        "source_label_id": str(uuid4()),
        "source_pesaje_id": str(uuid4()),
        "payload": payload,
    }
    item["payload_hash"] = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    class Graphics:
        @staticmethod
        def svg_commands(svg, x):
            assert "23/11/2026 - 10:21" in svg
            return f"BAR {x},0,400,400"

        @staticmethod
        def svg_preview(svg):
            return "<svg/>"

    monkeypatch.setattr(ScmPrelabelService, "_e1_graphics", staticmethod(lambda: Graphics))
    tspl, svg = PostReprintRenderer().render(item)
    assert "BAR 24,0,400,400" in tspl
    assert "QRCODE" not in tspl
    assert "POSTPESAJE_TSPL_6" in json.dumps(item["payload"])


def test_e1_long_text_is_measured_and_kept_inside_cells():
    service = ScmPrelabelService()
    machine = "MAQUINA DE EXTRUSION HT-380-A-LINEA-LARGA"
    piece = "PIEZA DE MUESTRA CON DESCRIPCION OPERATIVA EXTRA LARGA"
    color = "VERDE ESMERALDA SOLIDO DE ALTA RESISTENCIA"
    variant = "VARIANTE DE CATALOGO CON DESCRIPCION DE AUDITORIA MUY LARGA"
    pre = _payload(
        "PREPESAJE_TSPL_6",
        maquina=machine,
        pieza=piece,
        color=color,
        op="OP-000129-EXTRUSION-LARGA",
    )
    pre_svg = service._e1_svg(pre, "PREPESAJE", "24/11/2026 12:38")
    assert piece in pre_svg and color in pre_svg and pre["op"] in pre_svg
    _assert_measured_width(pre_svg, f"PZA: {piece}", 377)
    _assert_measured_width(pre_svg, f"COLOR: {color}", 377)

    post = _payload(
        "POSTPESAJE_TSPL_6",
        document_type="POSTPESAJE",
        maquina=machine,
        maquinista="MAQUINISTA CON NOMBRE OPERATIVO EXTRA LARGO",
        pieza=piece,
        color=color,
        peso_neto_real_kg="6.100",
        identidad_producto={
            "version": 1,
            "mode": "CATALOG_SNAPSHOT",
            "captured_at": "2026-11-24T12:00:00Z",
            "pieza": {"id": "pz-1", "nombre": piece, "version": 1},
            "color": {"nombre": color, "source": "MANGA_SNAPSHOT"},
            "variante": {
                "sku": "SKU-1",
                "nombre": variant,
                "catalog_version": "1",
                "source": "MANGA_SNAPSHOT",
            },
            "provenance": {"fixture": "long-text"},
        },
    )
    post_svg = service._e1_svg(post, "POSTPESAJE", "24/11/2026 12:38")
    assert piece in post_svg and color in post_svg and variant in post_svg
    assert 'x="99" y="184"' in post_svg
    _assert_measured_width(post_svg, variant, 285)
    _assert_measured_width(post_svg, post["maquinista"], 225)
    assert post["of_ot"] not in post_svg


def test_e1_typography_assigns_pdf_roles_to_primary_and_detail_text():
    payload = _payload(
        "POSTPESAJE_TSPL_6",
        document_type="POSTPESAJE",
        pesada_at="2026-11-24T11:49:13-05:00",
        peso_neto_real_kg="6.100",
        pieza="TOLVA MINERO POWER",
        color="VERDE SÓLIDO",
    )
    svg = ScmPrelabelService()._e1_svg(payload, "POSTPESAJE", "24/11/2026 12:00")
    root = ET.fromstring(svg)
    by_text = {"".join(node.itertext()): node for node in root.iter() if node.tag.endswith("text")}
    assert by_text["6,10 kg"].get("data-font-role") == "bold"
    assert by_text["TOLVA MINERO POWER"].get("data-font-role") == "bold"
    assert by_text["Aporte del último tramo"].get("data-font-role") == "regular"
    for value in (payload["maquinista"], "24/11/2026 - 11:49"):
        assert by_text[value].get("data-font-role") == "regular"
        assert by_text[value].get("font-size") == "16px"


def test_e1_graphics_validate_all_three_installed_faces_before_raster(monkeypatch):
    import plant_label_graphics as graphics

    calls = []
    monkeypatch.setattr(graphics, "_check_face", lambda path, style: calls.append((path, style)))
    graphics._font_paths()
    assert [style for _, style in calls] == ["bold", "regular"]


def test_e1_max_capture_weight_stays_in_the_value_cell():
    payload = _payload(
        "POSTPESAJE_TSPL_6",
        document_type="POSTPESAJE",
        peso_neto_real_kg="1000.000",
    )
    svg = ScmPrelabelService()._e1_svg(payload, "POSTPESAJE", "24/11/2026 12:00")
    assert "1000,00 kg" in svg
    _assert_measured_width(svg, "1000,00 kg", 205)


def test_e1_control_uses_the_plant_reference_scale_in_emitted_dots():
    from PIL import Image, ImageDraw

    payload = _payload("CONTROL_PESO_TSPL_3", document_type="CONTROL_PESO",
                       peso_neto_real_kg="4.900", aporte_desde_control_anterior_kg="1.200")
    tspl = ScmPrelabelService().generate_tspl({"labels": [_label(payload)]})
    ink = Image.new("1", (400, 400))
    pen = ImageDraw.Draw(ink)
    for line in tspl.splitlines():
        if line.startswith("BAR "):
            x, y, w, h = map(int, line[4:].split(","))
            if x < 464:
                x -= 24
                pen.rectangle((x, y, x+w-1, y+h-1), fill=1)
    # Same nominal text size, with more ink than the previous TE200 proof.
    for rectangle, expected, old_ink in [((117,85,390,111), (206,14), 1205),
                                        ((12,130,390,155), (298,19), 2397),
                                        ((207,191,388,233), (132,37), 1633)]:
        field = ink.crop(rectangle)
        left, top, right, bottom = field.getbbox()
        assert abs((right - left) - expected[0]) <= 5
        assert abs((bottom - top) - expected[1]) <= 3
        assert old_ink * 1.15 <= field.histogram()[1] <= old_ink * 1.50
    # Small dark lettering and white lettering on the black footer thicken
    # in opposite directions. The old proof had 511 dark and 954 white dots.
    assert ink.crop((13, 240, 264, 265)).histogram()[1] > 575
    assert ink.crop((11, 368, 389, 393)).histogram()[0] > 1050


def test_e1_activation_reports_missing_arial_faces(monkeypatch, tmp_path):
    import plant_label_graphics as graphics

    monkeypatch.setattr(graphics, "_font_path", lambda: str(tmp_path / "narrow.ttf"))
    monkeypatch.setenv("SCM_ARIAL_BOLD", str(tmp_path / "missing.ttf"))
    with pytest.raises(ValueError, match="Arial, Arial Bold y Arial Narrow Bold"):
        graphics.check_station_font()


@pytest.mark.parametrize(
    "version,document_type,extra",
    [
        ("PREPESAJE_TSPL_6", "PREPESAJE", {"correlativo": "004"}),
        (
            "CONTROL_PESO_TSPL_3",
            "CONTROL_PESO",
            {"peso_neto_real_kg": "4.900", "aporte_desde_control_anterior_kg": "1.200"},
        ),
        (
            "POSTPESAJE_TSPL_6",
            "POSTPESAJE",
            {"peso_neto_real_kg": "6.100", "aporte_desde_control_anterior_kg": "1.200"},
        ),
        (
            "POSTPESAJE_TSPL_6",
            "POSTPESAJE",
            {
                "peso_neto_real_kg": "6.100",
                "identidad_producto": {
                    "version": 1,
                    "mode": "CATALOG_SNAPSHOT",
                    "captured_at": "2026-11-24T12:00:00Z",
                    "provenance": {"fixture": "outer-box"},
                    "pieza": {"id": "pz-1", "nombre": "TOLVA MINERO POWER", "version": 1},
                    "color": {"nombre": "VERDE SÓLIDO", "source": "MANGA_SNAPSHOT"},
                    "variante": {
                        "sku": "SKU-1",
                        "nombre": "REGADERA PLAYA CHICA",
                        "catalog_version": "1",
                        "source": "MANGA_SNAPSHOT",
                    },
                },
            },
        ),
    ],
)
def test_e1_operational_stickers_share_the_mesa_outer_box(
    version, document_type, extra
):
    """The physical E1 frame is 398x363 inside the 864x382 TE200 page."""
    from PIL import Image, ImageChops, ImageDraw

    payload = _payload(version, document_type=document_type, **extra)
    tspl = ScmPrelabelService().generate_tspl({"labels": [_label(payload)]})
    drawing = Image.new("1", (400, 382), 1)
    pen = ImageDraw.Draw(drawing)
    for line in tspl.splitlines():
        if not line.startswith("BAR "):
            continue
        x, y, width, height = map(int, line[4:].split(","))
        if x >= 24 and x < 424:
            x -= 24
            pen.rectangle((x, y, x + width - 1, y + height - 1), fill=0)
    assert tspl.splitlines()[:4] == [
        "SIZE 864 dot,382 dot",
        "GAP 45 dot,0 dot",
        "DIRECTION 1",
        "REFERENCE 0,0",
    ]
    assert ImageChops.invert(drawing.convert("L")).getbbox() == (1, 9, 399, 372)


def test_e1_compression_rejects_dynamic_ink_in_declared_gutter():
    from PIL import Image, ImageDraw
    from plant_label_graphics import compress_vertical

    drawing = Image.new("1", (400, 400), 1)
    ImageDraw.Draw(drawing).point((200, 300), fill=0)
    with pytest.raises(ValueError, match="no se recorta"):
        compress_vertical(drawing, [(293, 312)])


def test_e1_preview_uses_calibrated_physical_viewport():
    payload = _payload("CONTROL_PESO_TSPL_3", document_type="CONTROL_PESO")
    svg = ScmPrelabelService().generate_preview_svg({"labels": [_label(payload)]})
    assert 'viewBox="0 0 864 382"' in svg
    assert 'width="864px" height="382px"' in svg


@pytest.mark.parametrize("correlativo", ["004", "999", "1000"])
def test_e1_pre_rows_and_correlativo_stay_inside_their_columns(correlativo):
    payload = _payload(
        "PREPESAJE_TSPL_6",
        correlativo=correlativo,
        maquina="MAQUINA DE EXTRUSION HT-380-A-LINEA-LARGA",
        operador="OPERADOR CON NOMBRE OPERATIVO EXTRA LARGO",
        op="OP-000129-EXTRUSION-LARGA",
    )
    svg = ScmPrelabelService()._e1_svg(payload, "PREPESAJE", "24/11/2026 12:38")
    _assert_measured_width(svg, "MÁQUINA: MAQUINA DE EXTRUSION HT-380-A-LINEA-LARGA", 236)
    _assert_measured_width(svg, "OPE: OPERADOR CON NOMBRE OPERATIVO EXTRA LARGO", 236)
    rendered_correlativo = str(int(correlativo))
    _assert_measured_width(svg, rendered_correlativo, 115)
    assert 'x="326" y="207"' in svg
