"""Genera las cuatro muestras E1 individuales para inspección local.

No abre impresoras ni publica nada. Cada ``.tspl`` es una hoja 2-up con la
segunda columna libre; los ``.id`` sirven para el lector de prueba: sólo la
preetiqueta contiene el código completo de manga.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent / "backend"
sys.path.insert(0, str(BACKEND))

from app.services.scm_prelabel_service import ScmPrelabelService  # noqa: E402


CODE = "OF000129-OT563-M004"
PRINTED_AT = datetime(2026, 11, 24, 17, 38, tzinfo=timezone.utc)


def common(version, document_type):
    return {
        "template": {"version": version, "layout": "E1_ARIAL_NARROW_BOLD"},
        "document_type": document_type,
        "codigo_manga": CODE,
        "of_ot": "OF-000129 - OT-000563",
        "fecha_ot": "24/11/2026",
        "maquina": "HT-380 A",
        "maquinista": "Said Villamizar",
        "operador": "Carlos García",
        "turno": "DÍA",
        "pieza": "TOLVA MINERO POWER",
        "pieza_color": "TOLVA MINERO POWER (PC-001)",
        "color": "VERDE SÓLIDO",
        "tipo_manga": "NORMAL",
        "kg_estimados": "4.896",
        "qr": {"v": 1, "label_id": "sample-e1", "label_type": "PREPESAJE"},
    }


def samples():
    pre = common("PREPESAJE_TSPL_6", "PREPESAJE")
    pre.update({"correlativo": "004", "fecha_ot_origen": "23/11/2026"})

    control = common("CONTROL_PESO_TSPL_3", "CONTROL_PESO")
    control.update({
        "control_type": "AVANCE_KG",
        "peso_neto_real_kg": "4.900",
        "aporte_desde_control_anterior_kg": "1.200",
        "pesada_at": "2026-11-24T10:00:00-05:00",
    })

    closure = common("POSTPESAJE_TSPL_6", "POSTPESAJE")
    closure.update({
        "peso_neto_real_kg": "6.100",
        "aporte_desde_control_anterior_kg": "1.200",
        "peso_fabricado_teorico_kg": "6.000",
        "unidad_medida": "KG",
        "fuente_cantidad": "PLAN_CONFIRMADO_POR_PESAJE",
        "pesada_at": "2026-11-24T12:00:00-05:00",
    })

    variant = dict(closure)
    variant["unidad_medida"] = "UN"
    variant["cantidad_confirmada_un"] = "100"
    variant["identidad_producto"] = {
        "version": 1,
        "mode": "CATALOG_SNAPSHOT",
        "captured_at": "2026-11-24T12:00:00Z",
        "pieza": {"id": "sample-pz", "nombre": "TOLVA MINERO POWER", "version": 1},
        "color": {"nombre": "VERDE SÓLIDO", "source": "MANGA_SNAPSHOT"},
        "variante": {
            "sku": "SAMPLE-1",
            "nombre": "REGADERA PLAYA CHICA",
            "catalog_version": "1",
            "source": "MANGA_SNAPSHOT",
        },
        "provenance": {"fixture": "e1-individual"},
    }
    return [("01", pre), ("02", control), ("03", closure), ("04", variant)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=HERE / "individuales")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    service = ScmPrelabelService()
    for index, (name, payload) in enumerate(samples(), start=1):
        label = {"payload": payload, "payload_hash": "a" * 64}
        job = {"labels": [label]}
        (args.out / f"{name}.tspl").write_text(
            service.generate_tspl(job, printed_at=PRINTED_AT), encoding="utf-8"
        )
        (args.out / f"{name}.id").write_text(
            CODE if index == 1 else "", encoding="utf-8"
        )
    print(f"Generadas 4 muestras E1 en {args.out}")


if __name__ == "__main__":
    main()
