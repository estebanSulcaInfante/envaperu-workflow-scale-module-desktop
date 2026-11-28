from datetime import datetime, timezone
import sqlite3

from mesa_central import CentralError, bind_central
from mesa_pilot import create_app
from mesa_scale import MesaScaleReader


class Central:
    def __init__(self):
        self.calls = []

    def call(self, method, path, data=None, key=None):
        self.calls.append((method, path, data, key))
        if path == "/receive" and len(self.calls) == 1:
            raise CentralError("Respuesta perdida", 503)
        return {"aceptado": True}, 200


class DefinitiveRejectThenAcceptCentral:
    def __init__(self):
        self.calls = []

    def call(self, method, path, data=None, key=None):
        self.calls.append((method, path, data, key))
        if path == "/receive" and len([call for call in self.calls if call[1] == "/receive"]) == 1:
            raise CentralError("Recepción deshabilitada por puesta en marcha cerrada", 409)
        return {"code": data["code"], "net_kg": data["captura"]["kg"], "operation_id": str(key)}, 201


class StateReceiptOnlyOperationCentral:
    def __init__(self):
        self.calls = []

    def call(self, method, path, data=None, key=None):
        self.calls.append((method, path, data, key))
        if path == "/receive":
            raise CentralError("Recepción deshabilitada por puesta en marcha cerrada", 409)
        if path == "/state":
            return {
                "units": [],
                "receipts": [{"code": "REAL-1", "operation_id": str(self.calls[0][3]), "cycle_id": 7, "net_kg": "2.000"}],
            }, 200
        return {}, 200


def test_retry_preserves_attested_reading_even_after_expiry(tmp_path):
    db = tmp_path / "dispositivo.sqlite3"
    station = Central()
    reader = MesaScaleReader("TEST")
    app = create_app(db, scale_reader=reader, central=station)
    bind_central(app, station)
    client = app.test_client()
    reader.feed_for_test(b"ST,NT,+   1.50kg\r\n")
    capture = client.post("/api/mesa/balanza/capturas", json={"codigo": "REAL-1"}).json
    payload = dict(code="REAL-1", net_kg="1.500", scale_token=capture["token"], request_id="same")
    assert client.post("/api/mesa/receive", json=payload).status_code == 503
    with sqlite3.connect(db) as conn:
        conn.execute("update mesa_scale_captures set expires_at='2000-01-01T00:00:00Z'")
    assert client.post("/api/mesa/receive", json=payload).status_code == 200
    assert station.calls[0] == station.calls[1]
    assert station.calls[1][2]["captura"]["kg"] == "1.50"
    assert client.post("/api/mesa/receive", json=dict(payload, net_kg="8")).status_code == 409
    assert client.post("/api/mesa/receive", json=dict(payload, captura={})).status_code == 422
    with sqlite3.connect(db) as conn:
        assert conn.execute("select count(*) from receipts").fetchone()[0] == 0
        assert conn.execute("select count(*) from units").fetchone()[0] == 0


def test_definitive_rejection_keeps_frozen_envelope_and_new_capture_uses_new_key(tmp_path):
    db = tmp_path / "definitive-rejection.sqlite3"
    central = DefinitiveRejectThenAcceptCentral()
    reader = MesaScaleReader("TEST")
    app = create_app(db, scale_reader=reader, central=central)
    bind_central(app, central)
    client = app.test_client()

    reader.feed_for_test(b"ST,NT,+   2.00kg\r\n")
    first_capture = client.post("/api/mesa/balanza/capturas", json={"codigo": "REAL-1"}).get_json()
    first = {"code": "REAL-1", "net_kg": "2.000", "scale_token": first_capture["token"], "request_id": "old-request"}
    rejected = client.post("/api/mesa/receive", json=first)
    assert rejected.status_code == 409

    # The operator may retry the same frozen operation after the authorization
    # update; it must use the persisted envelope rather than recapturing it.
    replay = client.post("/api/mesa/receive", json=first)
    assert replay.status_code == 201
    assert central.calls[0][2] == central.calls[1][2]
    assert central.calls[0][3] == central.calls[1][3]

    # A genuinely new measurement must be a new operation, not a digest clash
    # against the previous mesa_envio_pesaje envelope.
    reader.feed_for_test(b"ST,NT,+   3.00kg\r\n")
    second_capture = client.post("/api/mesa/balanza/capturas", json={"codigo": "REAL-1"}).get_json()
    second = {"code": "REAL-1", "net_kg": "3.000", "scale_token": second_capture["token"], "request_id": "new-request"}
    accepted = client.post("/api/mesa/receive", json=second)
    assert accepted.status_code == 201
    assert central.calls[-1][2]["captura"]["kg"] == "3.00"
    assert central.calls[-1][3] != central.calls[0][3]


def test_restart_reuses_original_envelope_when_same_request_and_weight_get_new_token(tmp_path):
    db = tmp_path / "restart-envelope.sqlite3"
    central = DefinitiveRejectThenAcceptCentral()

    first_reader = MesaScaleReader("TEST")
    first_app = create_app(db, scale_reader=first_reader, central=central)
    bind_central(first_app, central)
    first_client = first_app.test_client()
    first_reader.feed_for_test(b"ST,NT,+   5.80kg\r\n")
    first_capture = first_client.post("/api/mesa/balanza/capturas", json={"codigo": "REAL-1"}).get_json()
    payload = {"code": "REAL-1", "label_id": "label-1", "net_kg": "5.800", "scale_token": first_capture["token"], "request_id": "persisted-request"}
    assert first_client.post("/api/mesa/receive", json=payload).status_code == 409

    # Simulate a browser/app restart: the durable envelope and request_id
    # remain, but the in-memory capture map is gone and a fresh token is read.
    second_reader = MesaScaleReader("TEST")
    second_app = create_app(db, scale_reader=second_reader, central=central)
    bind_central(second_app, central)
    second_client = second_app.test_client()
    second_reader.feed_for_test(b"ST,NT,+   5.80kg\r\n")
    second_capture = second_client.post("/api/mesa/balanza/capturas", json={"codigo": "REAL-1"}).get_json()
    replay = second_client.post("/api/mesa/receive", json={**payload, "scale_token": second_capture["token"]})

    assert replay.status_code == 201
    assert second_capture["token"] != first_capture["token"]
    assert central.calls[1][2]["captura"]["token"] == first_capture["token"]
    assert central.calls[1][2]["captura"]["kg"] == "5.80"
    retry = {**payload, "scale_token": second_capture["token"]}
    assert second_client.post("/api/mesa/receive", json=retry).status_code == 201
    before = len(central.calls)
    assert second_client.post("/api/mesa/receive", json={**retry, "request_id": "otro-retiro"}).status_code == 409
    assert len(central.calls) == before


def test_frozen_envelope_weight_change_returns_explicit_conflict(tmp_path):
    db = tmp_path / "restart-weight-conflict.sqlite3"
    central = DefinitiveRejectThenAcceptCentral()
    reader = MesaScaleReader("TEST")
    app = create_app(db, scale_reader=reader, central=central)
    bind_central(app, central)
    client = app.test_client()
    reader.feed_for_test(b"ST,NT,+   5.80kg\r\n")
    first_capture = client.post("/api/mesa/balanza/capturas", json={"codigo": "REAL-1"}).get_json()
    payload = {"code": "REAL-1", "label_id": "label-1", "net_kg": "5.800", "scale_token": first_capture["token"], "request_id": "persisted-request"}
    assert client.post("/api/mesa/receive", json=payload).status_code == 409
    reader.feed_for_test(b"ST,NT,+   5.90kg\r\n")
    second_capture = client.post("/api/mesa/balanza/capturas", json={"codigo": "REAL-1"}).get_json()
    conflict = client.post("/api/mesa/receive", json={**payload, "net_kg": "5.900", "scale_token": second_capture["token"]})
    assert conflict.status_code == 409
    assert conflict.get_json()["code"] == "FROZEN_ENVELOPE_CONFLICT"


def test_state_enriches_central_operation_id_with_original_request_id(tmp_path):
    db = tmp_path / "state-correlation.sqlite3"
    central = StateReceiptOnlyOperationCentral()
    reader = MesaScaleReader("TEST")
    app = create_app(db, scale_reader=reader, central=central)
    bind_central(app, central)
    client = app.test_client()

    reader.feed_for_test(b"ST,NT,+   2.00kg\r\n")
    capture = client.post("/api/mesa/balanza/capturas", json={"codigo": "REAL-1"}).get_json()
    rejected = client.post(
        "/api/mesa/receive",
        json={"code": "REAL-1", "net_kg": "2.000", "scale_token": capture["token"], "request_id": "request-v4"},
    )
    assert rejected.status_code == 409

    state = client.get("/api/mesa/state")
    assert state.status_code == 200
    receipt = state.get_json()["receipts"][0]
    assert receipt["operation_id"] == str(central.calls[0][3])
    assert receipt["request_id"] == "request-v4"
    assert receipt["receive_request_id"] == "request-v4"


def test_no_capture_or_spoofed_origin_never_reaches_central(tmp_path):
    central = Central()
    app = create_app(tmp_path / "edge.db", scale_reader=MesaScaleReader(None, configured=False), central=central)
    bind_central(app, central)
    client = app.test_client()
    assert client.post("/api/mesa/receive", json={"code":"A", "net_kg":"1", "request_id":"123"}).status_code == 409
    assert client.post("/api/mesa/unions", headers={"Origin":"https://otro.example"}, json={"codes":["A","B"]}).status_code == 403
    assert not central.calls


def test_station_review_bookmark_opens_scm_without_device_credentials(tmp_path):
    from run_mesa_pilot import station_app

    app, _ = station_app(tmp_path / "mesa.sqlite", scale_unconfigured=True, central=Central())
    response = app.test_client().get("/inventario/revision")
    assert response.status_code == 302
    assert response.location == "https://envaperu-scm-dashboard.onrender.com/almacen/revision-faltantes"


def test_reweigh_contract_is_forwarded_with_server_attested_capture(tmp_path):
    station = Central()
    reader = MesaScaleReader("TEST")
    app = create_app(tmp_path / "reweigh-central.sqlite3", scale_reader=reader, central=station)
    bind_central(app, station)
    client = app.test_client()
    reader.feed_for_test(b"ST,GS,+   2.00kg\r\n")
    capture = client.post("/api/mesa/balanza/capturas", json={"codigo": "OF000129-OT563-M004"}).get_json()

    assert client.get("/api/mesa/inventario/sesiones-repesaje").status_code == 200
    candidate = client.post(
        "/api/mesa/inventario/repesaje-candidato",
        json={"codigo": "OF000129-OT563-M004", "sesion_id": "S1", "zona": "Z1"},
    )
    assert candidate.status_code == 200
    posted = client.post(
        "/api/mesa/inventario/repesajes",
        json={
            "sesion_id": "S1", "codigo": "OF000129-OT563-M004", "zona": "Z1",
            "bruto": "2.000", "tara": "0.100", "clave": "central-rw-1",
            "scale_token": capture["token"],
        },
    )
    assert posted.status_code == 200
    method, path, body, key = station.calls[-1]
    assert (method, path) == ("POST", "/inventario/repesajes")
    assert "captura" in body and body["captura"]["codigo"] == "OF000129-OT563-M004"
    assert "scale_token" not in body
    assert key is not None
    before = len(station.calls)
    changed = client.post("/api/mesa/inventario/repesajes", json={
        "sesion_id": "S2", "codigo": "OF000129-OT563-M004", "zona": "Z1",
        "bruto": "2.000", "tara": "0.200", "clave": "central-rw-1", "scale_token": capture["token"],
    })
    assert changed.status_code == 409
    assert len(station.calls) == before


def test_pending_state_query_is_forwarded_only_on_inventory_state_path(tmp_path):
    station = Central()
    app = create_app(tmp_path / "pending-view.sqlite3", scale_reader=MesaScaleReader(None, configured=False), central=station)
    bind_central(app, station)
    client = app.test_client()

    response = client.get("/api/mesa/inventario/estado?vista=pendientes")
    assert response.status_code == 200
    assert station.calls[-1][:2] == ("GET", "/inventario/estado?vista=pendientes")

    before = len(station.calls)
    assert client.get("/api/mesa/inventario/estado?vista=todo").status_code == 400
    assert len(station.calls) == before
    assert client.get("/api/mesa/inventario/sesiones-repesaje?vista=pendientes").status_code == 200
    assert station.calls[-1][:2] == ("GET", "/inventario/sesiones-repesaje")
