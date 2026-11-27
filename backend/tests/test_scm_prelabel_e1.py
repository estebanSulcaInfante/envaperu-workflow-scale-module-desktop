from datetime import datetime, timezone

import pytest

from app.services.scm_prelabel_service import ScmPrelabelService


CODE = "OF000129-OT563-M004"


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


def test_e1_cierre_usa_ot_efectiva_y_hora_de_emision(monkeypatch):
    payload = _payload(
        "POSTPESAJE_TSPL_6",
        document_type="POSTPESAJE",
        maquina="OT ORIGINAL NO USAR",
        turno="TURNO ORIGINAL NO USAR",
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
    assert "24/11/2026 12:38" in calls[0]
