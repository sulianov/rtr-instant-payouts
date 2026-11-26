import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.rails.rtr_emulator import iso20022 as iso
from tests.conftest import SIM_START


def transfer(**overrides):
    fields = dict(
        msg_id="MSG-1",
        created_at=SIM_START,
        end_to_end_id="e2e-1",
        amount_cents=5_000,
        creditor_name="Maple Candle Co",
        creditor_institution_id="901",
        creditor_account="1000001",
    )
    return iso.CreditTransferMsg(**(fields | overrides))


@pytest.mark.parametrize(
    "message",
    [
        transfer(),
        iso.StatusRequestMsg("MSG-2", SIM_START, "e2e-1"),
        iso.StatusReportMsg("RPT-1", SIM_START, "MSG-1", "e2e-1", iso.ACSC),
        iso.StatusReportMsg("RPT-2", SIM_START, "MSG-1", "e2e-1", iso.RJCT, "AC04"),
        iso.MessageRejectMsg(SIM_START, "MSG-1", "FF01", "not well-formed"),
    ],
)
def test_every_message_round_trips(message):
    assert iso.parse(iso.build(message)) == message


def test_pacs008_uses_the_iso_namespace_and_a_decimal_amount():
    xml = iso.build(transfer(amount_cents=123_456)).decode()
    assert iso.NS["pacs.008"] in xml
    assert '<IntrBkSttlmAmt Ccy="CAD">1234.56</IntrBkSttlmAmt>' in xml


@given(st.integers(min_value=1, max_value=10**13))
def test_amounts_round_trip_exactly(cents):
    assert iso.amount_to_cents(iso.cents_to_amount(cents)) == cents


@pytest.mark.parametrize("text", ["50", "50.0", "50.000", "-1.00", "0.00", "1e3", "", "50,00"])
def test_bad_amounts_are_rejected_not_rounded(text):
    with pytest.raises(iso.MessageError) as error:
        iso.amount_to_cents(text)
    assert error.value.reason_code == "AM12"


def test_cents_to_amount_refuses_floats_and_bools():
    for bad in (10.5, True, 0, -5):
        with pytest.raises(ValueError):
            iso.cents_to_amount(bad)


def test_wrong_currency_is_am03():
    xml = iso.build(transfer()).replace(b'Ccy="CAD"', b'Ccy="USD"')
    with pytest.raises(iso.MessageError) as error:
        iso.parse(xml)
    assert error.value.reason_code == "AM03"


def test_missing_element_is_ch21():
    xml = iso.build(transfer()).replace(b"<Nm>Maple Candle Co</Nm>", b"")
    with pytest.raises(iso.MessageError) as error:
        iso.parse(xml)
    assert error.value.reason_code == "CH21"


@pytest.mark.parametrize("xml", [b"not xml", b"<Document/>", b"<a xmlns='urn:other'/>"])
def test_garbage_is_ff01(xml):
    with pytest.raises(iso.MessageError) as error:
        iso.parse(xml)
    assert error.value.reason_code == "FF01"


def test_external_entities_are_not_resolved(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    xml = iso.build(transfer()).replace(b"Maple Candle Co", b"&xxe;")
    xml = xml.replace(
        b"?>",
        f'?><!DOCTYPE Document [<!ENTITY xxe SYSTEM "file://{secret}">]>'.encode(),
        1,
    )
    try:
        parsed = iso.parse(xml)
    except iso.MessageError:
        return  # refusing the message outright is fine too
    assert "TOP-SECRET" not in parsed.creditor_name
