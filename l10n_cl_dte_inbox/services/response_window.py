# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

"""Window of Law 19.983 to accept or claim a received DTE at the SII registry.

The receiver has eight calendar days from the SII reception of the DTE; after
that the SII refuses claims and events (codResp 8) and the DTE is irrevocably
accepted. The window is kept in Chile wall time, then stored in UTC.
"""

import logging
from datetime import timedelta

import pytz
from odoo.addons.l10n_cl_dte_gateway.services.claim_registry import (
    SiiClaimRegistryClient,
)
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)

LEGAL_WINDOW = timedelta(days=8)
CLOSING_SOON = timedelta(days=2)
CHILE_TZ = pytz.timezone("America/Santiago")
# Received DTE types and SII modes the acceptance and claim registry serves.
WINDOW_DOCUMENT_CODES = ("33", "34", "43")
WINDOW_ENVIRONMENTS = ("certification", "production")
# Reception dates are fetched while the window can still matter.
FETCH_LOOKBACK = timedelta(days=15)
FETCH_BATCH = 100


def chile_to_utc(local):
    """Convert a naive Chile local time to a naive UTC time."""
    return CHILE_TZ.localize(local).astimezone(pytz.utc).replace(tzinfo=None)


def response_deadline(received_utc):
    """End of the eight calendar days after the SII reception, in UTC."""
    local = pytz.utc.localize(received_utc).astimezone(CHILE_TZ)
    return chile_to_utc(local.replace(tzinfo=None) + LEGAL_WINDOW)


def window_state(deadline, now):
    """Classify the response window at ``now`` (both naive UTC)."""
    if not deadline:
        return "unknown"
    if now >= deadline:
        return "closed"
    if deadline - now <= CLOSING_SOON:
        return "closing"
    return "open"


def fetch_sii_reception(document):
    """Return the SII reception of an incoming DTE in naive UTC, or None."""
    received = SiiClaimRegistryClient(document.sii_environment).reception_date(
        document.company_id, document.issuer_vat, document.document_code, document.folio
    )
    return chile_to_utc(received) if received else None


def fetch_pending_receptions(documents):
    """Store the reception of each DTE; a registry failure only skips it."""
    for document in documents:
        try:
            with document.env.cr.savepoint():
                received = fetch_sii_reception(
                    document.with_company(document.company_id)
                )
                if received:
                    document._write_internal({"sii_received_at": received})
        except (UserError, ValidationError) as error:
            # The next run asks again; meanwhile the window stays unknown.
            _logger.warning(
                "SII reception date of incoming DTE %s not available: %s",
                document.id,
                error,
            )
