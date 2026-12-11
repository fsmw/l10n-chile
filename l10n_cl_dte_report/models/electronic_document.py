# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64

from odoo import _, models
from odoo.exceptions import UserError

from ..report.dte_document_report import render_ted_barcode
from .report_sample import _check_signed_identity, _extract_ted_bytes


class ElectronicDocument(models.Model):
    _inherit = "l10n_cl.electronic.document"

    def action_create_print_sample(self):
        self.ensure_one()
        if not self.env.user.has_group("l10n_cl_dte_core.group_dte_manager"):
            raise UserError(_("Only a DTE manager can create print samples."))
        sample = self.env["l10n_cl.dte.report.sample"].search(
            [("document_id", "=", self.id)], limit=1
        )
        if not sample:
            sample = self.env["l10n_cl.dte.report.sample"].create(
                {"document_id": self.id, "name": self.name}
            )
        return {
            "type": "ir.actions.act_window",
            "res_model": "l10n_cl.dte.report.sample",
            "res_id": sample.id,
            "view_mode": "form",
            "target": "current",
        }

    def _dte_print_resolution(self):
        """Return the SII resolution printed under the stamp of this DTE.

        Certification prints resolution 0 with the year of the certification
        resolution; demo and production print the company's SII resolution.
        """
        self.ensure_one()
        company = self.company_id.sudo()
        certification = self.sii_environment == "certification"
        resolution_date = (
            company.dte_certification_resolution_date
            if certification
            else company.dte_sii_resolution_date
        )
        return {
            "resolution_number": (
                "0" if certification else company.dte_sii_resolution_number or "0"
            ),
            "resolution_year": resolution_date.year if resolution_date else "",
        }

    def _dte_print_ted_barcode(self):
        """Render the PDF417 stamp from the verified signed XML of this DTE."""
        self.ensure_one()
        artifact = self._get_signed_artifact()
        artifact.action_verify_integrity()
        signed = base64.b64decode(
            artifact.with_context(bin_size=False).content, validate=True
        )
        # Extracting first turns malformed XML into a ValidationError.
        ted = _extract_ted_bytes(signed)
        _check_signed_identity(signed, self.document_code, self.folio)
        return render_ted_barcode(ted)
