"""Simplified ISO 20022 messages for the RTR emulator.

Modelled on the public ISO 20022 message definitions (iso20022.org), not on
any network's own specification. Only the fields this sandbox needs are
present; real messages carry far more. For the real RTR message set see
https://www.payments.ca/node/181.

  pacs.008  FI-to-FI customer credit transfer   (we send)
  pacs.028  FI-to-FI payment status request     (we send)
  pacs.002  FI-to-FI payment status report      (the exchange answers)
  admi.002  message reject                      (the exchange answers)

Amounts are decimal strings on the wire ("50.00") and integer cents in code.
The conversion never goes through a float.

Emulator convention, to confirm against the real spec: a `pacs.028` about an
end-to-end ID the exchange has never seen is answered with an `admi.002`
carrying reason `NOTF`. "Not found" is not a reject: it is not proof that no
money moved (ADR-3), so the adapter must never read it as one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from lxml import etree

from app.clock import to_iso

NS = {
    "pacs.008": "urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08",
    "pacs.028": "urn:iso:std:iso:20022:tech:xsd:pacs.028.001.03",
    "pacs.002": "urn:iso:std:iso:20022:tech:xsd:pacs.002.001.10",
    "admi.002": "urn:iso:std:iso:20022:tech:xsd:admi.002.001.01",
}
ROOT = {
    "pacs.008": "FIToFICstmrCdtTrf",
    "pacs.028": "FIToFIPmtStsReq",
    "pacs.002": "FIToFIPmtStsRpt",
    "admi.002": "admi.002.001.01",
}
CURRENCY = "CAD"

# Transaction statuses used in pacs.002 (ISO external payment status codes).
ACSC = "ACSC"  # settled
RJCT = "RJCT"  # rejected: proof no money moved
PDNG = "PDNG"  # pending: not final, ask again later
NOT_FOUND = "NOTF"  # admi.002 reason for a pacs.028 about an unknown payment

# Hardened parser: no external entities, no network, no DTD tricks (XXE).
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
_AMOUNT = re.compile(r"^(\d{1,13})\.(\d{2})$")


class MessageError(Exception):
    """The message can't be processed. Carries the admi.002 reason code."""

    def __init__(self, reason_code: str, description: str) -> None:
        super().__init__(f"{reason_code}: {description}")
        self.reason_code = reason_code
        self.description = description


# --- Messages ----------------------------------------------------------------


@dataclass(frozen=True)
class CreditTransferMsg:  # pacs.008
    msg_id: str
    created_at: datetime
    end_to_end_id: str
    amount_cents: int
    creditor_name: str
    creditor_institution_id: str
    creditor_account: str


@dataclass(frozen=True)
class StatusRequestMsg:  # pacs.028
    msg_id: str
    created_at: datetime
    original_end_to_end_id: str


@dataclass(frozen=True)
class StatusReportMsg:  # pacs.002
    msg_id: str
    created_at: datetime
    original_msg_id: str
    original_end_to_end_id: str
    status: str  # ACSC | RJCT | PDNG
    reason_code: str | None = None


@dataclass(frozen=True)
class MessageRejectMsg:  # admi.002
    created_at: datetime
    related_ref: str  # the MsgId of the rejected message, or "UNKNOWN"
    reason_code: str
    description: str = ""


Message = CreditTransferMsg | StatusRequestMsg | StatusReportMsg | MessageRejectMsg


# --- Amounts -----------------------------------------------------------------


def cents_to_amount(cents: int) -> str:
    if type(cents) is not int or cents <= 0:
        raise ValueError(f"amount must be positive integer cents, got {cents!r}")
    return f"{cents // 100}.{cents % 100:02d}"


def amount_to_cents(text: str) -> int:
    match = _AMOUNT.match(text or "")
    if not match:
        raise MessageError("AM12", f"invalid amount {text!r}: need digits and 2 decimals")
    cents = int(match.group(1)) * 100 + int(match.group(2))
    if cents <= 0:
        raise MessageError("AM12", "amount must be greater than zero")
    return cents


# --- Build -------------------------------------------------------------------


def build(msg: Message) -> bytes:
    if isinstance(msg, CreditTransferMsg):
        root, body = _document("pacs.008")
        _group_header(body, msg.msg_id, msg.created_at, nb_of_txs=True)
        _sub(body, "GrpHdr/SttlmInf/SttlmMtd", "CLRG")
        tx = _sub(body, "CdtTrfTxInf")
        _sub(tx, "PmtId/EndToEndId", msg.end_to_end_id)
        _sub(tx, "IntrBkSttlmAmt", cents_to_amount(msg.amount_cents)).set("Ccy", CURRENCY)
        _sub(tx, "CdtrAgt/FinInstnId/ClrSysMmbId/MmbId", msg.creditor_institution_id)
        _sub(tx, "Cdtr/Nm", msg.creditor_name)
        _sub(tx, "CdtrAcct/Id/Othr/Id", msg.creditor_account)
    elif isinstance(msg, StatusRequestMsg):
        root, body = _document("pacs.028")
        _group_header(body, msg.msg_id, msg.created_at)
        _sub(body, "TxInf/OrgnlEndToEndId", msg.original_end_to_end_id)
    elif isinstance(msg, StatusReportMsg):
        root, body = _document("pacs.002")
        _group_header(body, msg.msg_id, msg.created_at)
        tx = _sub(body, "TxInfAndSts")
        _sub(tx, "OrgnlGrpInf/OrgnlMsgId", msg.original_msg_id)
        _sub(tx, "OrgnlEndToEndId", msg.original_end_to_end_id)
        _sub(tx, "TxSts", msg.status)
        if msg.reason_code:
            _sub(tx, "StsRsnInf/Rsn/Cd", msg.reason_code)
    elif isinstance(msg, MessageRejectMsg):
        root, body = _document("admi.002")
        _sub(body, "RltdRef/Ref", msg.related_ref)
        reason = _sub(body, "Rsn")
        _sub(reason, "RjctgPtyRsn", msg.reason_code)
        _sub(reason, "RjctnDtTm", to_iso(msg.created_at))
        if msg.description:
            _sub(reason, "RsnDesc", msg.description)
    else:
        raise TypeError(f"not a message: {msg!r}")
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def _document(kind: str):
    ns = NS[kind]
    root = etree.Element(f"{{{ns}}}Document", nsmap={None: ns})
    body = etree.SubElement(root, f"{{{ns}}}{ROOT[kind]}")
    return root, body


def _group_header(body, msg_id: str, created_at: datetime, nb_of_txs: bool = False) -> None:
    _sub(body, "GrpHdr/MsgId", msg_id)
    _sub(body, "GrpHdr/CreDtTm", to_iso(created_at))
    if nb_of_txs:
        _sub(body, "GrpHdr/NbOfTxs", "1")


def _sub(parent, path: str, text: str | None = None):
    """Create (or reuse) each element on `path` under `parent`."""
    ns = etree.QName(parent).namespace
    node = parent
    for tag in path.split("/"):
        child = node.find(f"{{{ns}}}{tag}")
        node = child if child is not None else etree.SubElement(node, f"{{{ns}}}{tag}")
    if text is not None:
        node.text = text
    return node


# --- Parse -------------------------------------------------------------------


def parse(xml: bytes) -> Message:
    """Parse and validate. Raises MessageError (an admi.002 reason) if invalid."""
    try:
        root = etree.fromstring(xml, _PARSER)
    except (etree.XMLSyntaxError, ValueError) as error:
        raise MessageError("FF01", f"not well-formed XML: {error}") from error

    kinds = {ns: kind for kind, ns in NS.items()}
    qname = etree.QName(root)
    kind = kinds.get(qname.namespace)
    if qname.localname != "Document" or kind is None:
        raise MessageError("FF01", f"unknown message {qname.namespace!r}")
    body = root.find(f"{{{NS[kind]}}}{ROOT[kind]}")
    if body is None:
        raise MessageError("FF01", f"{kind} without {ROOT[kind]}")
    get = _Reader(body, NS[kind])

    if kind == "pacs.008":
        if get("GrpHdr/NbOfTxs") != "1":
            raise MessageError("FF01", "exactly one transaction per message")
        amount = get.element("CdtTrfTxInf/IntrBkSttlmAmt")
        if amount.get("Ccy") != CURRENCY:
            raise MessageError("AM03", f"currency must be {CURRENCY}")
        e2e = get("CdtTrfTxInf/PmtId/EndToEndId")
        if len(e2e) > 35:
            raise MessageError("FF01", "EndToEndId longer than 35 characters")
        return CreditTransferMsg(
            msg_id=get("GrpHdr/MsgId"),
            created_at=get.datetime("GrpHdr/CreDtTm"),
            end_to_end_id=e2e,
            amount_cents=amount_to_cents(amount.text),
            creditor_name=get("CdtTrfTxInf/Cdtr/Nm"),
            creditor_institution_id=get("CdtTrfTxInf/CdtrAgt/FinInstnId/ClrSysMmbId/MmbId"),
            creditor_account=get("CdtTrfTxInf/CdtrAcct/Id/Othr/Id"),
        )
    if kind == "pacs.028":
        return StatusRequestMsg(
            msg_id=get("GrpHdr/MsgId"),
            created_at=get.datetime("GrpHdr/CreDtTm"),
            original_end_to_end_id=get("TxInf/OrgnlEndToEndId"),
        )
    if kind == "pacs.002":
        status = get("TxInfAndSts/TxSts")
        if status not in (ACSC, RJCT, PDNG):
            raise MessageError("FF01", f"unknown transaction status {status!r}")
        return StatusReportMsg(
            msg_id=get("GrpHdr/MsgId"),
            created_at=get.datetime("GrpHdr/CreDtTm"),
            original_msg_id=get("TxInfAndSts/OrgnlGrpInf/OrgnlMsgId"),
            original_end_to_end_id=get("TxInfAndSts/OrgnlEndToEndId"),
            status=status,
            reason_code=get.optional("TxInfAndSts/StsRsnInf/Rsn/Cd"),
        )
    return MessageRejectMsg(
        created_at=get.datetime("Rsn/RjctnDtTm"),
        related_ref=get("RltdRef/Ref"),
        reason_code=get("Rsn/RjctgPtyRsn"),
        description=get.optional("Rsn/RsnDesc") or "",
    )


class _Reader:
    def __init__(self, body, ns: str) -> None:
        self._body, self._ns = body, ns

    def _path(self, path: str) -> str:
        return "/".join(f"{{{self._ns}}}{tag}" for tag in path.split("/"))

    def element(self, path: str):
        node = self._body.find(self._path(path))
        if node is None:
            raise MessageError("CH21", f"required element {path} missing")
        return node

    def __call__(self, path: str) -> str:
        text = (self.element(path).text or "").strip()
        if not text:
            raise MessageError("CH21", f"required element {path} is empty")
        return text

    def optional(self, path: str) -> str | None:
        node = self._body.find(self._path(path))
        return (node.text or "").strip() or None if node is not None else None

    def datetime(self, path: str) -> datetime:
        text = self(path)
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as error:
            raise MessageError("FF01", f"bad timestamp {text!r}") from error
        if moment.tzinfo is None:
            raise MessageError("FF01", f"timestamp without timezone {text!r}")
        return moment
