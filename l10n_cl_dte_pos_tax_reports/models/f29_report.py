# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models


class L10nClF29Report(models.TransientModel):
    _inherit = "l10n_cl.f29.report"

    def _compute_ppm_base(self):
        """Add the net sales booked by session-summary POS close entries."""
        orders = self.env["pos.order"]._get_f29_summary_orders(
            self.company_id, self.date_from, self.date_to
        )
        return self.company_id.currency_id.round(
            super()._compute_ppm_base() + orders._get_f29_untaxed_amount()
        )
