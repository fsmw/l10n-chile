# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, models


class AccountMove(models.Model):
    _inherit = "account.move"

    @api.constrains("partner_id", "company_id")
    def _check_dte_dispatch_references(self):
        """Re-check linked delivery guides when invoice partner or company changes."""
        references = self.dte_reference_ids.filtered("dispatch_document_id")
        if references:
            references._check_dispatch_document()
