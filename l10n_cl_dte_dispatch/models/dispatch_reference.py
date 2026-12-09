# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, fields, models

DISPATCH_MODEL = "l10n_cl.dte.dispatch"


class DteDispatchReference(models.Model):
    """A document the guide cites, sent to SII as a ``Referencia`` element."""

    _name = "l10n_cl.dte.dispatch.reference"
    _description = "Electronic dispatch guide reference"
    _order = "dispatch_id, id"

    dispatch_id = fields.Many2one(
        "l10n_cl.dte.dispatch",
        required=True,
        ondelete="cascade",
        index=True,
    )
    # CodRef is optional on a guide (SII obligation 3), so the code is too.
    reference_code = fields.Char(
        help="SII reference code (CodRef): 1 cancels, 2 corrects text and "
        "3 corrects amounts of the cited document. Leave empty otherwise."
    )
    referenced_document_type = fields.Char(
        help="SII document type of the cited document (TpoDocRef), "
        "for example 801 for a purchase order."
    )
    referenced_folio = fields.Char(help="Cited document number (FolioRef).")
    reference_date = fields.Date(help="Date of the cited document (FchRef).")
    reason = fields.Char(help="Reason of the reference (RazonRef).")

    @api.model_create_multi
    def create(self, vals_list):
        dispatch_ids = [vals["dispatch_id"] for vals in vals_list]
        self.env[DISPATCH_MODEL].browse(dispatch_ids)._check_not_frozen()
        return super().create(vals_list)

    def write(self, vals):
        self.dispatch_id._check_not_frozen()
        if "dispatch_id" in vals:
            self.env[DISPATCH_MODEL].browse(vals["dispatch_id"])._check_not_frozen()
        return super().write(vals)

    def unlink(self):
        self.dispatch_id._check_not_frozen()
        return super().unlink()

    def _dte_values(self):
        """Return the references as plain ``Referencia`` values, in entry order.

        Empty optional values are left out, so they never reach the XML.
        """
        values = []
        for reference in self.sorted("id"):
            item = {
                "document_type": (reference.referenced_document_type or "").strip(),
                "folio": (reference.referenced_folio or "").strip(),
                "date": fields.Date.to_string(reference.reference_date) or "",
            }
            code = (reference.reference_code or "").strip()
            if code:
                item["reference_code"] = code
            reason = (reference.reason or "").strip()
            if reason:
                item["reason"] = reason
            values.append(item)
        return values
