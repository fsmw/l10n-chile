# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, models


def _tag_ids(command_list):
    """Tag ids of a native ``[Command.set(ids)]`` value (see pos.session)."""
    return list(command_list[0][2]) if command_list else []


class PosOrder(models.Model):
    _inherit = "pos.order"

    @api.model
    def _get_f29_summary_orders(self, company, date_from, date_to):
        """Orders booked by a posted session-summary close entry of the period.

        Their boleta has no invoice: the session close entry books the sale.
        Invoiced orders are left out because the F29 already counts their
        invoice.
        """
        return self.sudo().search(
            [
                ("company_id", "=", company.id),
                ("session_id.dte_pos_accounting_mode", "=", "session_summary"),
                ("session_id.move_id.state", "=", "posted"),
                ("session_id.move_id.date", ">=", date_from),
                ("session_id.move_id.date", "<=", date_to),
                ("account_move", "=", False),
                ("dte_document_ids", "!=", False),
            ]
        )

    def _get_f29_document_code(self):
        self.ensure_one()
        return self.dte_document_ids[:1].document_code

    def _get_f29_booked_lines(self):
        """Values of the close entry lines that belong to this order.

        Uses the same per-order split that the native flow uses to reverse an
        order from its session close entry.
        """
        self.ensure_one()
        lines = self._prepare_aml_values_list_per_nature()
        return [
            {
                "nature": nature,
                "balance": values["balance"],
                "tax_tag_ids": _tag_ids(values.get("tax_tag_ids")),
                "tax_tag_invert": values.get("tax_tag_invert", False),
            }
            for nature in ("product", "tax")
            for values in lines.get(nature, [])
        ]

    def _get_f29_untaxed_amount(self):
        """Signed net amount booked for the orders, in company currency."""
        return -sum(
            line["balance"]
            for order in self
            for line in order._get_f29_booked_lines()
            if line["nature"] == "product"
        )
