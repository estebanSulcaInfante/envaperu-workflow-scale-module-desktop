"""Arbitraje persistente de lecturas del único lector de la estación."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import db


class ScaleClaimConflict(RuntimeError):
    pass


TABLE_SQL = """
CREATE TABLE IF NOT EXISTS scale_reading_claims (
    reading_id VARCHAR(128) PRIMARY KEY,
    purpose VARCHAR(32) NOT NULL,
    owner VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL,
    operation_id VARCHAR(128),
    weight_kg VARCHAR(32) NOT NULL,
    received_at_utc VARCHAR(64) NOT NULL,
    claimed_at_utc VARCHAR(64) NOT NULL,
    CONSTRAINT ck_scale_claim_purpose CHECK (purpose IN ('PRODUCTION', 'INVENTARIO')),
    CONSTRAINT ck_scale_claim_status CHECK (status IN ('CONSUMED'))
)
"""


def ensure_scale_arbitration_table():
    db.session.execute(text(TABLE_SQL))
    db.session.commit()


def claim_reading(*, reading_id, purpose, owner, weight_kg, received_at_utc, operation_id=None):
    values = {
        "reading_id": str(reading_id), "purpose": str(purpose), "owner": str(owner),
        "status": "CONSUMED", "operation_id": str(operation_id) if operation_id else None,
        "weight_kg": str(weight_kg), "received_at_utc": str(received_at_utc),
        "claimed_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    if values["purpose"] not in {"PRODUCTION", "INVENTARIO"}:
        raise ValueError("purpose no autorizado")
    try:
        with db.engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO scale_reading_claims
                    (reading_id, purpose, owner, status, operation_id, weight_kg, received_at_utc, claimed_at_utc)
                    VALUES (:reading_id, :purpose, :owner, :status, :operation_id, :weight_kg, :received_at_utc, :claimed_at_utc)"""),
                values,
            )
    except IntegrityError:
        with db.engine.begin() as connection:
            existing = connection.execute(
                text("SELECT purpose, owner, operation_id, weight_kg, received_at_utc FROM scale_reading_claims WHERE reading_id=:reading_id"),
                {"reading_id": values["reading_id"]},
            ).mappings().first()
        if existing and (existing["purpose"] == values["purpose"] and existing["owner"] == values["owner"]
                         and existing["operation_id"] == values["operation_id"]):
            return {**dict(existing), "reading_id": values["reading_id"], "status": "CONSUMED", "replayed": True}
        raise ScaleClaimConflict("La lectura ya fue consumida por otra operación")
    return {**values, "replayed": False}
