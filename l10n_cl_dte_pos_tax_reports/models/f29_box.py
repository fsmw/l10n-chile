# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models


class L10nClF29Box(models.Model):
    _inherit = "l10n_cl.f29.box"

    def _compute_values(self, company, date_from, date_to, factor):
        """Add the boletas booked by session-summary POS close entries."""
        count, amount = super()._compute_values(company, date_from, date_to, factor)
        orders = self._get_pos_summary_orders(company, date_from, date_to)
        if not orders:
            return count, amount
        orders, pos_amount = self._compute_pos_values(orders)
        pos_amount *= int(self.sign)
        if self.apply_proportional_factor:
            pos_amount = pos_amount * factor / 100.0
        return count + len(orders), company.currency_id.round(amount + pos_amount)

    def _get_pos_summary_orders(self, company, date_from, date_to):
        self.ensure_one()
        orders = self.env["pos.order"]
        if self.move_scope != "sale":
            return orders
        orders = orders._get_f29_summary_orders(company, date_from, date_to)
        if self.document_type_ids:
            codes = set(self.document_type_ids.mapped("code"))
            orders = orders.filtered(
                lambda order: order._get_f29_document_code() in codes
            )
        return orders

    def _compute_pos_values(self, orders):
        """Return ``(orders measured, amount)`` like the invoice computation."""
        if self.amount_source == "none":
            return orders, 0.0
        if self.amount_source == "untaxed":
            return orders, orders._get_f29_untaxed_amount()
        tags = self._get_tags()
        nature = "tax" if self.amount_source == "tax" else "product"
        measured = orders.browse()
        amount = 0.0
        for order in orders:
            for line in order._get_f29_booked_lines():
                if line["nature"] != nature:
                    continue
                line_tags = tags.browse(line["tax_tag_ids"]) & tags
                if not line_tags:
                    continue
                measured |= order
                line_sign = -1 if line["tax_tag_invert"] else 1
                for tag in line_tags:
                    tag_sign = -1 if tag.tax_negate else 1
                    amount += line["balance"] * line_sign * tag_sign
        return measured, amount
