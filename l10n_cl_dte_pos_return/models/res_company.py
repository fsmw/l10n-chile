# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    dte_pos_returns_enabled = fields.Boolean(
        string="Enable Chilean POS Returns",
        default=False,
        copy=False,
        groups="l10n_cl_dte_core.group_dte_manager",
        help="Allow referenced online POS goods returns within this company.",
    )

    def write(self, vals):
        if "dte_pos_returns_enabled" in vals:
            for company in self:
                if (
                    company.sudo().dte_pos_returns_enabled
                    != vals["dte_pos_returns_enabled"]
                ):
                    company._check_no_active_pos_session("dte_pos_returns_enabled")
        return super().write(vals)
