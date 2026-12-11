# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

"""SII QueryEstDte lookups: does SII hold one specific signed DTE?

An upload whose answer was lost has no TrackID, so only the DTE identity
(issuer, type, folio, receiver, date and total) can tell whether SII
registered it.
"""

import re
from datetime import timedelta

from odoo import _
from odoo.exceptions import ValidationError

from odoo.addons.l10n_cl_dte_core.tools.dte_payload import select_dte_payload
from odoo.addons.l10n_cl_dte_signing.services.certificate_identity import normalize_rut

from .certification_auth import SiiTransportError
from .production_response_parser import (
    TOKEN_REJECTED_CODES,
    parse_xml,
    soap_payload,
    text,
)

SII = "{http://www.sii.cl/SiiDte}"
DOCUMENT_NOT_RECEIVED = "not_received"
DOCUMENT_RECEIVED = "received"
DOCUMENT_INCONCLUSIVE = "inconclusive"
# getEstDte answers ESTADO FAU with ERR_CODE 3 for "Documento No Recibido por
# el SII". No other answer proves that SII lacks the DTE.
_NOT_RECEIVED_ANSWER = ("FAU", "3")
# DOK: received with matching data. DNK: received, but its data differ.
_RECEIVED_STATES = frozenset({"DOK", "DNK"})
# SII registers a DTE only after it finishes processing its envelope, which is
# asynchronous: minutes normally, but hours under peak load. Until a full day
# has passed, "not received" may mean "not processed yet". Resending a DTE SII
# already holds gets the copy rejected as a duplicate, which would hide the
# real outcome, so a late resend is the safe failure.
NOT_RECEIVED_MIN_AGE = timedelta(hours=24)
# Reconcile attempt codes. Only RECONCILE_NOT_RECEIVED releases a resend.
RECONCILE_NOT_RECEIVED = "sii_document_not_received"
RECONCILE_RECEIVED = "sii_document_received"
RECONCILE_TOO_RECENT = "sii_document_not_received_too_recent"
RECONCILE_INCONCLUSIVE = "sii_document_status_inconclusive"
# WSDL part order of QueryEstDte.getEstDte; SII binds the RPC parts by order.
QUERY_PARAMETERS = (
    "RutConsultante",
    "DvConsultante",
    "RutCompania",
    "DvCompania",
    "RutReceptor",
    "DvReceptor",
    "TipoDte",
    "FolioDte",
    "FechaEmisionDte",
    "MontoDte",
)


def _rut(value):
    number, verifier = normalize_rut(value).split("-")
    return number, verifier


def _header_value(header, path):
    value = header.findtext(path)
    if not value or not value.strip():
        raise ValidationError(
            _("The signed DTE lacks the data SII needs to look it up.")
        )
    return value.strip()


def document_query_parameters(dte_bytes, issuer_vat, consultant_vat):
    """Return the getEstDte parts, without token, read from the signed DTE."""
    try:
        payload = select_dte_payload(parse_xml(dte_bytes))
    except ValueError as error:
        raise ValidationError(
            _("The SII lookup needs one signed DTE payload.")
        ) from error
    header = payload.find(SII + "Encabezado")
    if header is None:
        raise ValidationError(
            _("The signed DTE lacks the data SII needs to look it up.")
        )
    issuer = _header_value(header, f"{SII}Emisor/{SII}RUTEmisor")
    if normalize_rut(issuer) != normalize_rut(issuer_vat):
        raise ValidationError(
            _("The signed DTE belongs to another issuer than this company.")
        )
    issued = _header_value(header, f"{SII}IdDoc/{SII}FchEmis")
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", issued)
    total = _header_value(header, f"{SII}Totales/{SII}MntTotal")
    if not match or not re.fullmatch(r"\d{1,18}", total):
        raise ValidationError(_("The signed DTE date or total is invalid."))
    year, month, day = match.groups()
    consultant = _rut(consultant_vat)
    company = _rut(issuer)
    receiver = _rut(_header_value(header, f"{SII}Receptor/{SII}RUTRecep"))
    values = (
        *consultant,
        *company,
        *receiver,
        _header_value(header, f"{SII}IdDoc/{SII}TipoDTE"),
        _header_value(header, f"{SII}IdDoc/{SII}Folio"),
        # getEstDte expects DDMMAAAA, unlike the ISO date inside the DTE.
        f"{day}{month}{year}",
        total,
    )
    return dict(zip(QUERY_PARAMETERS, values, strict=True))


def parse_document_status(content):
    """Classify a getEstDte answer; only FAU with error 3 means not received."""
    root = soap_payload(content, "getEstDte")
    state = text(root, "ESTADO")
    error = text(root, "ERR_CODE", required=False)
    if (state, error) == _NOT_RECEIVED_ANSWER:
        verdict = DOCUMENT_NOT_RECEIVED
    elif state in _RECEIVED_STATES:
        verdict = DOCUMENT_RECEIVED
    else:
        verdict = DOCUMENT_INCONCLUSIVE
    return {
        "state": verdict,
        "transport_code": state,
        "error_code": error,
        "raw_response": content,
    }


def query_document_status(auth, company, parameters):
    """Ask SII for one DTE; refresh a rejected token and ask once more."""
    response = None
    try:
        for retry in (False, True):
            response = auth.soap(
                "QueryEstDte",
                "getEstDte",
                {**parameters, "Token": auth.token(company)},
            )
            result = parse_document_status(response)
            if retry or result["transport_code"] not in TOKEN_REJECTED_CODES:
                return result
            # SII rejected the cached token; it reported nothing about the DTE.
            auth.invalidate_token(company)
        return result
    except ValidationError as error:
        raise SiiTransportError(str(error), response=response) from None
