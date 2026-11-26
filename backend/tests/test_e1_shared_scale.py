from datetime import datetime, timezone

import pytest

from e1_shared_scale import SharedProductionScaleReader, SharedScaleReadError
from mesa_pilot import create_app
from run_mesa_pilot import station_app


class JsonResponse:
    def __init__(self, value):
        self.value = value

    def read(self):
        import json
        return json.dumps(self.value).encode("utf-8")


class StationSnapshot:
    def __init__(self, *, age_seconds=0, weight=2.125, stable=True, claim_replayed=False):
        self.now = datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc)
        self.snapshot = {
            "peso_kg": weight,
            "stable": stable,
            "reading_id": "READ-1",
            "received_at_utc": (self.now.timestamp() - age_seconds),
        }
        self.claim_replayed = claim_replayed
        self._set_timestamp()

    def _set_timestamp(self):
        self.snapshot["received_at_utc"] = datetime.fromtimestamp(
            self.snapshot["received_at_utc"], timezone.utc
        ).isoformat().replace("+00:00", "Z")

    def __call__(self, request, timeout):
        if request.method == "POST":
            return JsonResponse({"replayed": self.claim_replayed})
        if request.full_url.endswith("/status"):
            return JsonResponse({"port": "COM4", "baud_rate": 9600, "connected": True, "listening": True})
        return JsonResponse(self.snapshot)


def make_reader(source, freshness_seconds=None):
    return SharedProductionScaleReader(
        "http://127.0.0.1:5050",
        opener=source,
        clock=lambda: source.now,
        freshness_seconds=freshness_seconds,
    )


def test_shared_reader_returns_kg_and_never_opens_serial():
    source = StationSnapshot()
    reader = make_reader(source)

    status = reader.status()
    capture = reader.snapshot_for("INV-DEMO-001")

    assert reader.uses_serial is False
    assert reader.start() is False
    assert status["nombre"] == "Balanza de producción · PESAJE-PLANTA-01"
    assert status["base"] == "KG"
    assert status["kg"] == "2.125"
    assert capture["base"] == "KG"
    assert capture["source"] == "PESAJE-PLANTA-01/shared-read-only"

    with pytest.raises(SharedScaleReadError, match="medición fresca"):
        reader.snapshot_for("INV-DEMO-002")


def test_shared_reader_rejects_stale_and_unstable_snapshot():
    stale = StationSnapshot(age_seconds=6)
    assert make_reader(stale, freshness_seconds=5).status()["disponible"] is False
    with pytest.raises(SharedScaleReadError, match="caducó"):
        make_reader(stale, freshness_seconds=5).snapshot_for("INV-DEMO-001")

    unstable = StationSnapshot(stable=False)
    assert make_reader(unstable).status()["disponible"] is False
    with pytest.raises(SharedScaleReadError, match="estable"):
        make_reader(unstable).snapshot_for("INV-DEMO-001")


def test_shared_reader_does_not_invent_age_limit_without_ticket_policy():
    delayed = StationSnapshot(age_seconds=60)
    capture = make_reader(delayed).snapshot_for("INV-DEMO-001")
    assert capture["reading_id"] == "READ-1"


def test_shared_reader_restart_does_not_reuse_replayed_claim():
    source = StationSnapshot(claim_replayed=True)
    capture = make_reader(source).snapshot_for("INV-DEMO-001")
    assert capture["claim_replayed"] is True


def test_e1_routes_share_snapshot_and_block_returns(tmp_path):
    source = StationSnapshot()
    reader = make_reader(source)
    app, _ = station_app(
        tmp_path / "e1.sqlite3",
        shared_station_url="http://127.0.0.1:5050",
        inventory_only=True,
    )
    # El test no usa red: inyecta el lector autorizado en el mismo proceso.
    app.extensions["mesa_scale_reader"] = reader
    app.config.update(TESTING=True)
    client = app.test_client()

    assert client.post("/api/mesa/receive", json={}).status_code == 404
    assert client.get("/inventario/c66").status_code == 404
    assert client.get("/api/mesa/retornos/etiquetas/X.svg").status_code == 404

    response = client.post(
        "/api/mesa/balanza/capturas",
        json={"codigo": "INV-DEMO-001"},
    )
    assert response.status_code == 201
    assert response.get_json()["base"] == "KG"

    replay = client.post(
        "/api/mesa/balanza/capturas",
        json={"codigo": "INV-DEMO-001"},
    )
    assert replay.status_code == 200
    assert replay.get_json()["replayed"] is True

    reused = client.post(
        "/api/mesa/balanza/capturas",
        json={"codigo": "INV-DEMO-002"},
    )
    assert reused.status_code == 409
    assert "medición fresca" in reused.get_json()["error"]

