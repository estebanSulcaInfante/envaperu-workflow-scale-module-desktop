from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import create_app
from app.routes.balanza import _on_weight_received, get_last_scale_snapshot
from app.services.scale_arbitration import ScaleClaimConflict, claim_reading


def _app(path):
    return create_app(
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{path.as_posix()}",
            "SYNC_ENABLED": False,
            "MONITORING_ENABLED": False,
            "ALLOW_SCALE_SIMULATION": False,
            "STATION_CODE": "PESAJE-PLANTA-01",
        },
        start_workers=False,
    )


def _reading(app, weight=4.125):
    with app.app_context():
        _on_weight_received(weight)
        value = get_last_scale_snapshot()
        return value


def test_inventory_claim_blocks_production_for_same_reading(tmp_path):
    app = _app(tmp_path / "inventory-first.db")
    snapshot = _reading(app)
    with app.app_context():
        first = claim_reading(
            reading_id=snapshot["reading_id"], purpose="INVENTARIO", owner="ESTACION-1-INV",
            operation_id="E1-op-1", weight_kg="4.125", received_at_utc=snapshot["received_at_utc"].isoformat(),
        )
        assert first["status"] == "CONSUMED"
        with pytest.raises(ScaleClaimConflict):
            claim_reading(
                reading_id=snapshot["reading_id"], purpose="PRODUCTION", owner="PESAJE-PLANTA-01",
                operation_id="F2-op-1", weight_kg="4.125", received_at_utc=snapshot["received_at_utc"].isoformat(),
            )


def test_production_claim_blocks_inventory_endpoint(tmp_path):
    app = _app(tmp_path / "production-first.db")
    snapshot = _reading(app, 5.250)
    with app.app_context():
        claim_reading(
            reading_id=snapshot["reading_id"], purpose="PRODUCTION", owner="PESAJE-PLANTA-01",
            operation_id="F2-op-2", weight_kg="5.250", received_at_utc=snapshot["received_at_utc"].isoformat(),
        )
    response = app.test_client().post(
        "/api/balanza/lecturas/claim",
        json={"reading_id": snapshot["reading_id"], "purpose": "INVENTARIO", "owner": "ESTACION-1-INV", "operation_id": "E1-op-2"},
    )
    assert response.status_code == 409
    assert response.get_json()["code"] == "SCALE_READING_CLAIMED"


def test_http_claim_cannot_impersonate_production(tmp_path):
    app = _app(tmp_path / "identity.db")
    snapshot = _reading(app, 5.875)
    response = app.test_client().post(
        "/api/balanza/lecturas/claim",
        json={"reading_id": snapshot["reading_id"], "purpose": "PRODUCTION", "owner": "PESAJE-PLANTA-01"},
    )
    assert response.status_code == 403
    assert response.get_json()["code"] == "SCALE_CLAIM_IDENTITY_INVALID"


def test_claim_survives_application_restart(tmp_path):
    database = tmp_path / "restart.db"
    app = _app(database)
    snapshot = _reading(app, 6.375)
    with app.app_context():
        claim_reading(
            reading_id=snapshot["reading_id"], purpose="INVENTARIO", owner="ESTACION-1-INV",
            operation_id="E1-restart", weight_kg="6.375", received_at_utc=snapshot["received_at_utc"].isoformat(),
        )
    restarted = _app(database)
    with restarted.app_context():
        with pytest.raises(ScaleClaimConflict):
            claim_reading(
                reading_id=snapshot["reading_id"], purpose="PRODUCTION", owner="PESAJE-PLANTA-01",
                operation_id="F2-after-restart", weight_kg="6.375", received_at_utc=snapshot["received_at_utc"].isoformat(),
            )


def test_concurrent_claims_return_one_winner_and_one_conflict(tmp_path):
    app = _app(tmp_path / "race.db")
    snapshot = _reading(app, 7.500)

    def attempt(purpose, owner):
        try:
            with app.app_context():
                claim_reading(
                    reading_id=snapshot["reading_id"], purpose=purpose, owner=owner,
                    operation_id=owner, weight_kg="7.500",
                    received_at_utc=snapshot["received_at_utc"].isoformat(),
                )
            return "won"
        except ScaleClaimConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda args: attempt(*args),
            [("INVENTARIO", "ESTACION-1-INV"), ("PRODUCTION", "PESAJE-PLANTA-01")],
        ))
    assert sorted(results) == ["conflict", "won"]
