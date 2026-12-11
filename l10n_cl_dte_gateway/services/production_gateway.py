import hashlib
import uuid

from odoo import _
from odoo.exceptions import UserError, ValidationError

from odoo.addons.l10n_cl_dte_core.tools.dte_payload import select_dte_payload

from .envelope_composer import SiiEnvelopeComposer
from .production_response_parser import parse_xml
from .production_transport import ProductionSiiTransport
from .sii_gateway import SiiGateway

# DTE types SII receives individually as one-DTE EnvioDTE uploads. Boletas 39
# and 41 use the separate SII REST channel.
SUPPORTED_PRODUCTION_DTE_CODES = frozenset(
    {"33", "34", "43", "46", "52", "56", "61", "110", "111", "112"}
)
# Certification (maullin) accepts the same EnvioDTE types as Production.
SUPPORTED_DTE_CODES = {
    "certification": SUPPORTED_PRODUCTION_DTE_CODES,
    "production": SUPPORTED_PRODUCTION_DTE_CODES,
}
# Real SII environments that receive individual DTEs as one-DTE EnvioDTE uploads.
SII_ENVELOPE_ENVIRONMENTS = frozenset(SUPPORTED_DTE_CODES)


def environment_label(environment):
    """Return the user-facing name of a real SII environment."""
    return _("Certification") if environment == "certification" else _("Production")


class ProductionSiiGateway(SiiGateway):
    """Implement the durable per-DTE gateway contract using one-DTE envelopes.

    The gateway is bound to one real SII environment: Production (palena) or
    Certification (maullin). Its name predates Certification issuance.
    """

    def __init__(
        self,
        transport_factory=None,
        document_validator_getter=None,
        environment="production",
    ):
        """Accept injectable transport and per-type document validation."""
        if environment not in SII_ENVELOPE_ENVIRONMENTS:
            raise ValidationError(_("The DTE SII environment is invalid."))
        self.environment = environment
        self.transport_factory = transport_factory or self._default_transport()
        self.document_validator_getter = document_validator_getter

    def _default_transport(self):
        if self.environment == "certification":
            from .certification_document_transport import (
                CertificationDocumentTransport,
            )

            return CertificationDocumentTransport
        return ProductionSiiTransport

    def validate_configuration(self, company, environment):
        """Reject unready configuration before the job enters sending."""
        if environment != self.environment:
            raise UserError(_("The SII gateway is bound to another environment."))
        self._transport().validate_configuration(company, environment)
        return True

    def check_document_code(self, document_code):
        """Reject DTE types this environment does not transmit individually."""
        if document_code not in SUPPORTED_DTE_CODES[self.environment]:
            raise UserError(
                _(
                    "%(environment)s DTE transport currently supports document "
                    "types %(codes)s.",
                    environment=environment_label(self.environment),
                    codes=", ".join(
                        sorted(SUPPORTED_DTE_CODES[self.environment], key=int)
                    ),
                )
            )
        return True

    def validate_request(self, company, environment, request_bytes):
        """Verify retained envelope bytes with this environment's transport."""
        return self._transport().validate_request(company, environment, request_bytes)

    def _transport(self):
        transport = self.transport_factory()
        if self.document_validator_getter:
            transport.document_validator_getter = self.document_validator_getter
        return transport

    def send_document(
        self, company, environment, request_bytes, idempotency_key, scenario
    ):
        """Wrap one signed DTE, upload it, and normalize its receipt."""
        envelope = self.prepare_document(company, environment, request_bytes)
        return self.send_envelope(company, environment, envelope, idempotency_key)

    def prepare_document(self, company, environment, request_bytes):
        """Compose exact signed transport bytes without performing network I/O."""
        self.validate_configuration(company, environment)
        company = company.sudo()
        dte = parse_xml(request_bytes)
        if dte.tag != "{http://www.sii.cl/SiiDte}DTE":
            raise ValidationError(_("The SII request must be one signed DTE."))
        try:
            payload = select_dte_payload(dte)
        except ValueError as error:
            raise ValidationError(
                _("The SII request has no single DTE payload.")
            ) from error
        self.check_document_code(
            payload.findtext(
                "{http://www.sii.cl/SiiDte}Encabezado/{http://www.sii.cl/SiiDte}IdDoc"
                "/{http://www.sii.cl/SiiDte}TipoDTE"
            )
        )
        envelope = SiiEnvelopeComposer(self.document_validator_getter).compose(
            company,
            [request_bytes],
            {
                "id": "SetDTE-" + uuid.uuid4().hex,
                "sender_vat": company.dte_sii_sender_vat,
                # SII certification envelopes always declare resolution 0.
                "resolution_number": "0"
                if environment == "certification"
                else company.dte_sii_resolution_number,
                "resolution_date": company.dte_certification_resolution_date
                if environment == "certification"
                else company.dte_sii_resolution_date,
            },
            environment=environment,
        )
        return envelope

    def send_envelope(self, company, environment, request_bytes, idempotency_key):
        """Send previously retained signed envelope bytes exactly once."""
        self.validate_configuration(company, environment)
        result = self._transport().send_envelope(
            company, environment, request_bytes, idempotency_key
        )
        result["is_simulated"] = False
        result["request_digest"] = hashlib.sha256(request_bytes).hexdigest()
        return result

    def query_status(
        self, company, environment, track_id, scenario, query_number, idempotency_key
    ):
        """Resolve the SII status for the single DTE represented by this submission."""
        result = self._transport().query_envelope(company, environment, track_id)
        counts = result.get("counts", [])
        if result.get("transport_code") in {"RCT", "RFR", "RSC"}:
            # SII rejects the entire envelope before generating DTE counters.
            result["state"] = "rejected"
        elif len(counts) == 1 and counts[0]["INFORMADOS"] == 1:
            row = counts[0]
            result["state"] = (
                "rejected"
                if row["RECHAZADOS"] == 1
                else "accepted"
                if row["ACEPTADOS"] + row["REPAROS"] == 1
                else "processing"
            )
            if row["REPAROS"]:
                result["error_summary"] = _(
                    "SII accepted this DTE with observations; review the retained "
                    "response evidence."
                )
        elif result.get("state") in {
            "accepted",
            "rejected",
            "accepted_with_observations",
        }:
            result["state"] = "processing"
        result["is_simulated"] = False
        return result

    def reconcile_submission(self, company, environment, identity, scenario):
        """Reconcile a possibly dispatched submission without retransmitting it."""
        track_id = identity.get("track_id")
        if not track_id:
            raise UserError(
                _(
                    "No TrackID was received. Review the SII portal before any "
                    "manual retry; automatic resend is blocked."
                )
            )
        return self.query_status(
            company,
            environment,
            track_id,
            scenario,
            1,
            identity.get("idempotency_key", ""),
        )

    def query_document(self, company, environment, dte_bytes):
        """Ask SII whether it registered one signed DTE; never uploads."""
        self.validate_configuration(company, environment)
        result = self._transport().query_document(company, environment, dte_bytes)
        result["is_simulated"] = False
        return result

    def query_envelope(self, company, environment, track_id):
        """Delegate a TrackID query to this environment's transport."""
        return self._transport().query_envelope(company, environment, track_id)
