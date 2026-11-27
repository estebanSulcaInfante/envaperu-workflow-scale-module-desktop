import sqlite3

import pytest

from mesa_pilot import create_app
from mesa_printer import MesaPrinterService
from mesa_inventory_sticker import render_sticker


@pytest.fixture()
def client(tmp_path):
    app = create_app(tmp_path / "repesaje.sqlite3")
    app.config.update(TESTING=True)
    with app.test_client() as test_client:
        yield test_client


class FakeSpool:
    PRINTER_ENUM_LOCAL = 2
    PRINTER_ENUM_CONNECTIONS = 4

    def __init__(self, *, fail=False):
        self.fail = fail
        self.writes = 0

    def EnumPrinters(self, *_args):
        return [{"pPrinterName": "TSC-ESTACION-2", "Status": 0, "Attributes": 0}]

    def GetPrinter(self, *_args):
        return {"pPrinterName": "TSC-ESTACION-2", "Status": 0, "Attributes": 0}

    def OpenPrinter(self, _name): return "HANDLE"
    def StartDocPrinter(self, *_args): return None
    def StartPagePrinter(self, *_args): return None

    def WritePrinter(self, _handle, payload):
        self.writes += 1
        if self.fail:
            raise OSError("spooler reset")
        return len(payload)

    def EndPagePrinter(self, *_args): return None
    def EndDocPrinter(self, *_args): return None
    def ClosePrinter(self, *_args): return None


def test_contract_resolves_stock_identity_and_reweighs_without_c66_read(client):
    catalog = client.get("/api/mesa/inventario/sesiones-repesaje")
    assert catalog.status_code == 200
    payload = catalog.get_json()
    assert {"sesiones", "zonas"} <= set(payload)

    session = client.post(
        "/api/mesa/inventario/sesiones",
        json={"zona": "Z-ALMACEN-PIEZAS", "clave": "open-reweigh-session"},
    ).get_json()["id"]
    candidate = client.post(
        "/api/mesa/inventario/repesaje-candidato",
        json={"codigo": "INV-DEMO-001", "sesion_id": session, "zona": "Z-ALMACEN-PIEZAS"},
    )
    assert candidate.status_code == 200
    assert candidate.get_json()["neto"] == "1.500"

    response = client.post(
        "/api/mesa/inventario/repesajes",
        json={
            "sesion_id": session,
            "codigo": "INV-DEMO-001",
            "zona": "Z-ALMACEN-PIEZAS",
            "bruto": "2.000",
            "tara": "0.125",
            "clave": "reweigh-001",
            "captura": {"source": "test", "stable": True},
        },
    )
    assert response.status_code == 201
    result = response.get_json()
    assert result["neto"] == "1.875"
    assert result["neto_anterior"] == "1.500"
    assert result["diferencia"] == "0.375"
    assert result["repesaje_id"]

    state = client.get("/api/mesa/inventario/estado").get_json()
    manga = next(item for item in state["mangas"] if item["codigo"] == "INV-DEMO-001")
    assert manga["neto"] == "1.500"
    assert not any(read["codigo"] == "INV-DEMO-001" for s in state["sesiones"] for read in s["lecturas"])

    replay = client.post(
        "/api/mesa/inventario/repesajes",
        json={
            "sesion_id": session,
            "codigo": "INV-DEMO-001",
            "zona": "Z-ALMACEN-PIEZAS",
            "bruto": "2.000",
            "tara": "0.125",
            "clave": "reweigh-001",
            "captura": {"source": "test", "stable": True},
        },
    )
    assert replay.status_code == 200
    assert replay.get_json()["repesaje_id"] == result["repesaje_id"]


def test_reweigh_candidate_and_post_are_limited_to_session_cut(client):
    session = client.post(
        "/api/mesa/inventario/sesiones",
        json={"zona": "Z-ALMACEN-PIEZAS", "clave": "scope-session"},
    ).get_json()["id"]
    for code in ("INV-DEMO-001", "INV-DEMO-002"):
        candidate = client.post(
            "/api/mesa/inventario/repesaje-candidato",
            json={"codigo": code, "sesion_id": session, "zona": "Z-ALMACEN-PIEZAS"},
        )
        assert candidate.status_code == 200

    with client.application.app_context():
        db = client.application.config["MESA_DB_PATH"]
    connection = sqlite3.connect(db)
    connection.execute(
        """
        INSERT INTO inv_mangas
            (codigo, label_id, articulo_id, zona_id, estado, neto, updated_at)
        VALUES ('INV-AFTER-CUT', '00000000-0000-4000-8000-000000000777',
                'ART-TAPA-AZUL', 'Z-ALMACEN-PIEZAS', 'DISPONIBLE', '1.200', '2026-11-26T00:00:00Z')
        """
    )
    connection.commit()
    connection.close()
    outside = client.post(
        "/api/mesa/inventario/repesaje-candidato",
        json={"codigo": "INV-AFTER-CUT", "sesion_id": session, "zona": "Z-ALMACEN-PIEZAS"},
    )
    assert outside.status_code == 409
    assert "corte" in outside.get_json()["error"]
    blocked_post = client.post(
        "/api/mesa/inventario/repesajes",
        json={
            "sesion_id": session,
            "codigo": "INV-AFTER-CUT",
            "zona": "Z-ALMACEN-PIEZAS",
            "bruto": "1.300",
            "tara": "0.100",
            "clave": "scope-outside-post",
            "captura": {"source": "test", "stable": True},
        },
    )
    assert blocked_post.status_code == 409


def _saved_reweigh(client, key):
    session = client.post(
        "/api/mesa/inventario/sesiones",
        json={"zona": "Z-ALMACEN-PIEZAS", "clave": f"{key}-session"},
    ).get_json()["id"]
    return client.post(
        "/api/mesa/inventario/repesajes",
        json={
            "sesion_id": session,
            "codigo": "INV-DEMO-001",
            "zona": "Z-ALMACEN-PIEZAS",
            "bruto": "2.000",
            "tara": "0.100",
            "clave": f"{key}-reweigh",
            "captura": {"source": "test", "stable": True},
        },
    ).get_json()


def test_reweigh_print_key_replays_without_second_spool_after_lost_202(client):
    result = _saved_reweigh(client, "print-replay")
    spool = FakeSpool()
    client.application.extensions["mesa_printer_service"] = MesaPrinterService(spool)
    path = f"/api/mesa/inventario/repesajes/{result['repesaje_id']}/etiqueta/print"
    first = client.post(path, json={"printer_name": "TSC-ESTACION-2", "print_key": "attempt-1"})
    assert first.status_code == 202
    # El cliente simula que perdió ese 202 y vuelve a enviar la misma intención.
    replay = client.post(path, json={"printer_name": "TSC-ESTACION-2", "print_key": "attempt-1"})
    assert replay.status_code == 202
    assert replay.get_json()["replayed"] is True
    assert spool.writes == 1


def test_reweigh_print_uncertain_is_durable_and_never_retries_same_key(client):
    result = _saved_reweigh(client, "print-uncertain")
    spool = FakeSpool(fail=True)
    client.application.extensions["mesa_printer_service"] = MesaPrinterService(spool)
    path = f"/api/mesa/inventario/repesajes/{result['repesaje_id']}/etiqueta/print"
    first = client.post(path, json={"printer_name": "TSC-ESTACION-2", "print_key": "attempt-uncertain"})
    assert first.status_code == 503
    assert first.get_json()["safe_to_retry"] is False
    second = client.post(path, json={"printer_name": "TSC-ESTACION-2", "print_key": "attempt-uncertain"})
    assert second.status_code == 503
    assert second.get_json()["safe_to_retry"] is False
    assert spool.writes == 1


def test_reweigh_rejects_idempotency_key_with_different_measurement(client):
    session = client.post(
        "/api/mesa/inventario/sesiones",
        json={"zona": "Z-ALMACEN-PIEZAS", "clave": "open-reweigh-conflict"},
    ).get_json()["id"]
    body = {
        "sesion_id": session,
        "codigo": "INV-DEMO-001",
        "zona": "Z-ALMACEN-PIEZAS",
        "bruto": "2.000",
        "tara": "0.000",
        "clave": "reweigh-conflict",
        "captura": {"source": "test", "stable": True},
    }
    assert client.post("/api/mesa/inventario/repesajes", json=body).status_code == 201
    body["bruto"] = "2.100"
    conflict = client.post("/api/mesa/inventario/repesajes", json=body)
    assert conflict.status_code == 409
    assert "clave" in conflict.get_json()["error"]


def test_reweigh_label_is_snapshot_and_scoped_by_uuid(client):
    session = client.post(
        "/api/mesa/inventario/sesiones",
        json={"zona": "Z-ALMACEN-PIEZAS", "clave": "open-reweigh-label"},
    ).get_json()["id"]
    result = client.post(
        "/api/mesa/inventario/repesajes",
        json={
            "sesion_id": session,
            "codigo": "INV-DEMO-001",
            "zona": "Z-ALMACEN-PIEZAS",
            "bruto": "2.000",
            "tara": "0.100",
            "clave": "reweigh-label",
            "captura": {"source": "test", "stable": True},
        },
    ).get_json()
    label = client.get(f"/api/mesa/inventario/repesajes/{result['repesaje_id']}/etiqueta")
    assert label.status_code == 200
    assert label.get_json() == {
        "codigo": "INV-DEMO-001",
        "pieza": "Tapa",
        "color": "Azul",
        "bruto": "2.000",
        "tara": "0.100",
        "neto": "1.900",
        "neto_anterior": "1.500",
        "diferencia": "0.400",
        "label_id": label.get_json()["label_id"],
        "qr_value": label.get_json()["qr_value"],
        "fecha": label.get_json()["fecha"],
        "turno": label.get_json()["turno"],
    }
    # La impresión es una instantánea del repesaje, no una proyección viva.
    with client.application.app_context():
        db = client.application.config["MESA_DB_PATH"]
    connection = sqlite3.connect(db)
    connection.execute(
        "UPDATE inv_articulos SET nombre = 'Artículo cambiado', color = 'Negro' "
        "WHERE id = (SELECT articulo_id FROM inv_mangas WHERE codigo = 'INV-DEMO-001')"
    )
    connection.execute(
        "UPDATE inv_mangas SET label_id = '00000000-0000-4000-8000-000000000999' "
        "WHERE codigo = 'INV-DEMO-001'"
    )
    connection.commit()
    connection.close()
    frozen = client.get(f"/api/mesa/inventario/repesajes/{result['repesaje_id']}/etiqueta").get_json()
    assert frozen["pieza"] == "Tapa"
    assert frozen["color"] == "Azul"
    assert frozen["label_id"] == label.get_json()["label_id"]
    svg = client.get(f"/api/mesa/inventario/repesajes/{result['repesaje_id']}/etiqueta.svg?formato=50x50")
    tspl = client.get(f"/api/mesa/inventario/repesajes/{result['repesaje_id']}/etiqueta.tspl?formato=50x50")
    assert svg.status_code == 200
    assert tspl.status_code == 200
    assert b"QRCODE" not in tspl.data


def test_reweigh_sticker_has_code128_and_generic_code_route_cannot_forge_it(client):
    unit = {
        "codigo": "OF000129-OT563-M004",
        "label_id": "00000000-0000-4000-8000-000000000123",
        "qr_value": '{"v":1,"label_id":"00000000-0000-4000-8000-000000000123"}',
        "pieza": "TOLVA MINERO POWER",
        "color": "VERDE SÓLIDO",
        "bruto": "8.100",
        "tara": "0.100",
        "neto": "8.000",
    }
    tspl = render_sticker(unit, "repesaje", "50x50", "tspl")
    assert 'BAR 102,272,2,64' in tspl
    assert "TEXT " not in tspl
    assert "REVERSE " not in tspl
    assert "QRCODE" not in tspl
    svg = render_sticker(unit, "repesaje", "50x50", "svg")
    assert "REPESAJE DE INVENTARIO" in svg
    assert 'font-size="39"' in svg
    generic = client.post(
        "/api/mesa/inventario/etiquetas/OF000129-OT563-M004/repesaje/print",
        json={"printer_name": "never-used"},
    )
    assert generic.status_code == 404


def test_reweigh_code128_does_not_require_qr_label_in_central_strict_mode():
    tspl = render_sticker(
        {
            "codigo": "OF000129-OT563-M004",
            "pieza": "TOLVA MINERO POWER",
            "color": "VERDE SÓLIDO",
            "bruto": "8.100",
            "tara": "0.100",
            "neto": "8.000",
        },
        "repesaje", "50x50", "tspl", strict_qr=True,
    )
    assert "BAR " in tspl
    assert "TEXT " not in tspl
    assert "REPESAJE DE INVENTARIO" in render_sticker(
        {
            "codigo": "OF000129-OT563-M004",
            "pieza": "TOLVA MINERO POWER",
            "color": "VERDE SÓLIDO",
            "bruto": "8.100",
            "tara": "0.100",
            "neto": "8.000",
        },
        "repesaje", "50x50", "svg", strict_qr=True,
    )
    assert "QRCODE" not in tspl


def test_reweigh_preserves_missing_shift_snapshot_fallback():
    unit = {
        "codigo": "OF000129-OT563-M004",
        "pieza": "TOLVA MINERO POWER",
        "color": "VERDE SÓLIDO",
        "bruto": "8.100",
        "tara": "0.100",
        "neto": "8.000",
        "fecha": "2026-11-25T10:00:00Z",
        "turno": None,
    }
    dated = render_sticker(unit, "repesaje", "50x50", "svg")
    assert "25/11/2026 · SIN TURNO" in dated

    unit.pop("fecha")
    undated = render_sticker(unit, "repesaje", "50x50", "svg")
    assert "SIN TURNO" in undated
