import sys
import types
import json
import sqlite3

import pytest

from mesa_pilot import create_app
from mesa_printer import MesaPrinterService, PrinterEmissionUncertain, PrinterUnavailable
from qr_contract import compact_qr_value


def productive_tspl_quoted(value):
    return str(value or "").replace("\\", "\\\\").replace('"', '\\[\"]')


class FakeWin32:
    PRINTER_ENUM_LOCAL = 2
    PRINTER_ENUM_CONNECTIONS = 4

    def __init__(self, *, fail_write=False):
        self.fail_write = fail_write
        self.calls = []

    def EnumPrinters(self, _flags, name, level):
        self.calls.append("enum")
        return [self.GetPrinter(None, 2)]

    def GetPrinter(self, handle, level):
        return {"pPrinterName": "TSC-ESTACION-2", "Status": 0, "Attributes": 0}

    def OpenPrinter(self, name):
        self.calls.append(("open", name))
        if name != "TSC-ESTACION-2":
            raise OSError("not found")
        return "HANDLE"

    def StartDocPrinter(self, handle, level, doc):
        self.calls.append(("doc", handle, level, doc))

    def StartPagePrinter(self, handle):
        self.calls.append(("page", handle))

    def WritePrinter(self, handle, payload):
        self.calls.append(("write", handle, payload))
        if self.fail_write:
            raise OSError("spooler reset")
        return len(payload)

    def EndPagePrinter(self, handle):
        self.calls.append(("end-page", handle))

    def EndDocPrinter(self, handle):
        self.calls.append(("end-doc", handle))

    def ClosePrinter(self, handle):
        self.calls.append(("close", handle))


def test_service_requires_explicit_windows_queue():
    service = MesaPrinterService(FakeWin32())
    with pytest.raises(PrinterUnavailable):
        service.print_tspl("SIZE 109 mm, 50 mm\r\nPRINT 1,1", "")


def test_virtual_and_offline_queues_cannot_receive_tspl():
    for details in [{"pPrinterName": "Microsoft Print to PDF"},
                    {"pPrinterName": "TSC", "Status": 0x80}, {"pDriverName": "TSC", "Attributes": 0x400}]:
        driver = FakeWin32()
        driver.GetPrinter = lambda *args: details
        assert not MesaPrinterService(driver).available_printers()
        with pytest.raises(PrinterUnavailable):
            MesaPrinterService(driver).print_tspl("PRINT 1,1", "TSC-ESTACION-2")
        assert not any(call[0] == "doc" for call in driver.calls if isinstance(call, tuple))


def test_service_sends_one_2up_job_to_selected_queue():
    driver = FakeWin32()
    result = MesaPrinterService(driver).print_tspl("SIZE 109 mm, 50 mm\r\nPRINT 1,1", "TSC-ESTACION-2")
    assert result == {"status": "QUEUED", "printer_name": "TSC-ESTACION-2"}
    assert [call[0] for call in driver.calls if isinstance(call, tuple)] == ["open", "doc", "page", "write", "end-page", "end-doc", "close"]


def test_write_failure_is_uncertain_and_not_reported_as_success():
    with pytest.raises(PrinterEmissionUncertain):
        MesaPrinterService(FakeWin32(fail_write=True)).print_tspl("PRINT 1,1", "TSC-ESTACION-2")


def test_short_write_is_uncertain():
    driver = FakeWin32()
    driver.WritePrinter = lambda handle, payload: len(payload) - 1
    with pytest.raises(PrinterEmissionUncertain):
        MesaPrinterService(driver).print_tspl("PRINT 1,1", "TSC-ESTACION-2")


def test_status_without_win32_driver_has_no_false_connected_signal(tmp_path):
    app = create_app(tmp_path / "mesa.sqlite3")
    app.extensions["mesa_printer_service"] = MesaPrinterService(types.SimpleNamespace(
        EnumPrinters=lambda _flags: [],
        PRINTER_ENUM_LOCAL=2,
        PRINTER_ENUM_CONNECTIONS=4,
    ))
    response = app.test_client().get("/api/mesa/printer/status")
    assert response.status_code == 200
    assert response.get_json()["connected"] is False
    assert response.get_json()["available"] == []


def test_central_label_source_is_used_and_identity_prints_one_copy(tmp_path):
    class Central:
        def __init__(self):
            self.calls = []

        def label(self, code, area):
            self.calls.append((code, area))
            return {"codigo": code, "label_id": "00000000-0000-4000-8000-000000000321", "qr_value": compact_qr_value("00000000-0000-4000-8000-000000000321"), "pieza": "Tapa", "color": "Azul", "zona": "C66", "bruto": None, "tara": None, "neto": None}

    central = Central()
    app = create_app(tmp_path / "mesa.sqlite3")
    app.extensions["mesa_central"] = central
    app.extensions["mesa_printer_service"] = MesaPrinterService(FakeWin32())
    response = app.test_client().post(
        "/api/mesa/inventario/etiquetas/INV-CENTRAL/identidad/print",
        json={"printer_name": "TSC-ESTACION-2"},
    )
    assert response.status_code == 202
    assert response.get_json()["copies"] == 1
    assert central.calls == [("INV-CENTRAL", "inventario")]


def test_central_identity_without_qr_value_is_printable_with_code128(tmp_path):
    class Central:
        def label(self, code, area):
            return {"codigo": code, "pieza": "Tapa", "color": "Azul", "zona": "C66"}

    driver = FakeWin32()
    app = create_app(tmp_path / "mesa.sqlite3")
    app.extensions["mesa_central"] = Central()
    app.extensions["mesa_printer_service"] = MesaPrinterService(driver)
    response = app.test_client().post(
        "/api/mesa/inventario/etiquetas/INV-CENTRAL/identidad/print",
        json={"printer_name": "TSC-ESTACION-2"},
    )

    assert response.status_code == 202
    assert response.get_json()["copies"] == 1
    assert any(call[0] == "write" for call in driver.calls if isinstance(call, tuple))


def test_return_label_routes_use_code128_and_allow_missing_qr(tmp_path):
    class Central:
        def __init__(self, with_qr):
            self.with_qr = with_qr

        def label(self, code, area):
            value = {
                "codigo": code, "pieza": "Tapa", "color": "Azul",
                "zona": "Retorno de armado", "neto": "2.125",
            }
            if self.with_qr:
                value["label_id"] = "00000000-0000-4000-8000-000000000322"
                value["qr_value"] = compact_qr_value(value["label_id"])
            return value

    app = create_app(tmp_path / "mesa-central-return.sqlite3")
    app.extensions["mesa_central"] = Central(True)
    app.extensions["mesa_printer_service"] = MesaPrinterService(FakeWin32())
    client = app.test_client()
    preview = client.get("/api/mesa/retornos/etiquetas/RET-CENTRAL.svg")
    tspl = client.get("/api/mesa/retornos/etiquetas/RET-CENTRAL.tspl")
    printed = client.post(
        "/api/mesa/retornos/etiquetas/RET-CENTRAL/print",
        json={"printer_name": "TSC-ESTACION-2"},
    )

    assert preview.status_code == 200
    assert tspl.status_code == 200
    assert tspl.data.startswith(b"SIZE 864 dot,382 dot\r\nGAP 45 dot,0 dot\r\n")
    assert b"BAR " in tspl.data
    assert b"TEXT " not in tspl.data
    assert b"REVERSE " not in tspl.data
    assert b"QRCODE" not in tspl.data
    assert printed.status_code == 202

    app.extensions["mesa_central"] = Central(False)
    missing_preview = client.get("/api/mesa/retornos/etiquetas/RET-CENTRAL.svg")
    missing_print = client.post(
        "/api/mesa/retornos/etiquetas/RET-CENTRAL/print",
        json={"printer_name": "TSC-ESTACION-2"},
    )
    assert missing_preview.status_code == 200
    assert missing_print.status_code == 202


def test_return_label_routes_use_pilot_sqlite_identity(tmp_path):
    app = create_app(tmp_path / "mesa-local-return.sqlite3")
    client = app.test_client()
    code = client.post(
        "/api/mesa/unions", json={"codes": ["OFDEMO-OT101-M001", "OFDEMO-OT101-M002"]}
    ).get_json()["code"]
    client.post(
        "/api/mesa/receive",
        json={"code": code, "net_kg": "2.125", "request_id": "printer-return-local"},
    )
    unit = next(item for item in client.get("/api/mesa/state").get_json()["units"] if item["code"] == code)
    preview = client.get(f"/api/mesa/retornos/etiquetas/{code}.svg")
    tspl = client.get(f"/api/mesa/retornos/etiquetas/{code}.tspl")

    assert preview.status_code == 200
    assert tspl.status_code == 200
    assert tspl.data.startswith(b"SIZE 864 dot,382 dot\r\nGAP 45 dot,0 dot\r\n")
    assert b"BAR " in tspl.data
    assert b"TEXT " not in tspl.data
    assert b"REVERSE " not in tspl.data
    assert b"QRCODE" not in tspl.data


def test_return_print_key_deduplicates_one_2up_job_and_replays_receipt(tmp_path):
    class Central:
        def label(self, code, area):
            return {"codigo": code, "label_id": "00000000-0000-4000-8000-000000000323", "qr_value": compact_qr_value("00000000-0000-4000-8000-000000000323"), "pieza": "Tapa", "color": "Azul", "zona": "Retorno", "neto": "5.800"}

    driver = FakeWin32()
    app = create_app(tmp_path / "mesa-return-print-dedupe.sqlite3")
    app.extensions["mesa_central"] = Central()
    app.extensions["mesa_printer_service"] = MesaPrinterService(driver)
    client = app.test_client()
    payload = {"printer_name": "TSC-ESTACION-2", "print_key": "return:request-1", "expected_kind": "retorno"}

    first = client.post("/api/mesa/retornos/etiquetas/RET-DEDUPE/print", json=payload)
    replay = client.post("/api/mesa/retornos/etiquetas/RET-DEDUPE/print", json=payload)

    assert first.status_code == 202
    assert replay.status_code == 202
    assert replay.get_json()["replayed"] is True
    assert len([call for call in driver.calls if isinstance(call, tuple) and call[0] == "write"]) == 1


def test_return_print_expected_kind_prevents_printing_identity_as_return(tmp_path):
    class Central:
        def label(self, code, area):
            return {"codigo": code, "pieza": "Tapa", "color": "Azul", "zona": "Retorno"}

    driver = FakeWin32()
    app = create_app(tmp_path / "mesa-return-print-kind.sqlite3")
    app.extensions["mesa_central"] = Central()
    app.extensions["mesa_printer_service"] = MesaPrinterService(driver)
    response = app.test_client().post(
        "/api/mesa/retornos/etiquetas/RET-KIND/print",
        json={"printer_name": "TSC-ESTACION-2", "print_key": "return:request-2", "expected_kind": "retorno"},
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "LABEL_KIND_MISMATCH"
    assert not any(call[0] == "write" for call in driver.calls if isinstance(call, tuple))


def test_return_print_rejects_stale_operation_before_reserving_or_writing(tmp_path):
    class Central:
        def label(self, code, area):
            return {
                "codigo": code, "label_id": "00000000-0000-4000-8000-000000000324",
                "qr_value": compact_qr_value("00000000-0000-4000-8000-000000000324"),
                "pieza": "Tapa", "color": "Azul", "zona": "Retorno", "neto": "5.800",
                "receipt_operation_id": "op-B",
            }

    driver = FakeWin32()
    app = create_app(tmp_path / "mesa-return-print-operation.sqlite3")
    app.extensions["mesa_central"] = Central()
    app.extensions["mesa_printer_service"] = MesaPrinterService(driver)
    client = app.test_client()

    stale = client.post(
        "/api/mesa/retornos/etiquetas/RET-OP/print",
        json={"printer_name": "TSC-ESTACION-2", "print_key": "print-A", "expected_kind": "retorno", "expected_operation_id": "op-A"},
    )
    assert stale.status_code == 409
    assert stale.get_json()["code"] == "RECEIPT_CYCLE_MISMATCH"
    assert not any(call[0] == "write" for call in driver.calls if isinstance(call, tuple))

    current = client.post(
        "/api/mesa/retornos/etiquetas/RET-OP/print",
        json={"printer_name": "TSC-ESTACION-2", "print_key": "print-B", "expected_kind": "retorno", "expected_operation_id": "op-B"},
    )
    assert current.status_code == 202


def test_historical_mesa_union_identity_uses_origins_metadata(tmp_path):
    app = create_app(tmp_path / "mesa-historical-union.sqlite3")
    with sqlite3.connect(app.config["MESA_DB_PATH"]) as connection:
        connection.execute(
            """
            INSERT INTO units
                (code, label_id, piece, color, lot, status, origins_json, origin_key, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """,
            (
                "MESA-001", "00000000-0000-4000-8000-000000000999",
                "TAPA", "AZUL", None,
                json.dumps(["OFDEMO-OT101-M001", "OFDEMO-OT101-M002"]),
                "historical-mesa-001", "2026-11-24T00:00:00Z",
            ),
        )
    response = app.test_client().get("/api/mesa/retornos/etiquetas/MESA-001.svg")
    assert response.status_code == 200
    assert "UNIÓN DE MANGAS" in response.get_data(as_text=True)
    assert "IDENTIDAD DE MANGA" not in response.get_data(as_text=True)

