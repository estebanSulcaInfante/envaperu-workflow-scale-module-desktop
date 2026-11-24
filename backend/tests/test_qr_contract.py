import json
from uuid import uuid4

import pytest

from qr_contract import (
    QrContractError,
    compact_qr_value,
    parse_compact_qr,
    pilot_label_id,
    qr_value_for,
)


def test_compact_contract_is_canonical_and_roundtrips():
    label_id = str(uuid4())
    value = compact_qr_value(label_id)
    assert value == json.dumps({"v": 1, "label_id": label_id}, sort_keys=True, separators=(",", ":"))
    assert parse_compact_qr(value) == label_id
    assert set(json.loads(value)) == {"v", "label_id"}
    alternate_order = json.dumps({"v": 1, "label_id": label_id}, separators=(",", ":"))
    assert qr_value_for(qr_value=alternate_order) == alternate_order


def test_central_qr_value_is_required_and_cannot_be_replaced_by_plain_code():
    with pytest.raises(QrContractError, match="qr_value"):
        qr_value_for(code="MANGA-1")
    with pytest.raises(QrContractError):
        qr_value_for(qr_value="MANGA-1")


def test_pilot_identity_is_reproducible_in_its_own_scope():
    first = pilot_label_id("mesa-inventory", "INV-MESA-001")
    assert first == pilot_label_id("mesa-inventory", "INV-MESA-001")
    assert first != pilot_label_id("mesa-returns", "INV-MESA-001")
