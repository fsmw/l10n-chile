# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import _, fields, models
from odoo.exceptions import UserError

DISPATCH_MODEL = "l10n_cl.dte.dispatch"
# SII IndTraslado 1: the transfer is a sale; TipoDespacho 2: the issuer
# delivers to the customer's premises. Both stay editable on the draft guide.
SALE_TRANSFER = "1"
ISSUER_DELIVERY = "2"


def _address(partner):
    return " ".join(
        part.strip() for part in (partner.street, partner.street2) if part
    ) or (partner.city or "")


class StockPicking(models.Model):
    _inherit = "stock.picking"

    dte_dispatch_ids = fields.One2many(
        DISPATCH_MODEL, "picking_id", string="Dispatch Guides", readonly=True
    )

    def action_create_dte_dispatch(self):
        """Create the draft DTE 52 guide of a validated delivery."""
        self.ensure_one()
        if self.state != "done" or self.picking_type_code != "outgoing":
            raise UserError(_("Only a validated delivery can have a dispatch guide."))
        if self.dte_dispatch_ids:
            raise UserError(_("This delivery already has a dispatch guide."))
        partner = self.partner_id
        if not partner:
            raise UserError(_("Set the customer of the delivery first."))
        company = self.company_id
        issue_date = fields.Date.context_today(self)
        dispatch = self.env[DISPATCH_MODEL].create(
            {
                "company_id": company.id,
                "sii_environment": (
                    "production"
                    if company.dte_sii_environment == "production"
                    else "certification"
                ),
                "source_kind": "stock_picking",
                "source_key": f"stock.picking:{self.id}",
                "picking_id": self.id,
                "issue_date": issue_date,
                "partner_id": partner.id,
                "transfer_indicator": SALE_TRANSFER,
                "dispatch_type_code": ISSUER_DELIVERY,
                "origin_address": _address(
                    self.picking_type_id.warehouse_id.partner_id or company.partner_id
                ),
                "destination_address": _address(partner),
                "destination_commune": partner.city or False,
                "currency_id": company.currency_id.id,
                "line_ids": [
                    fields.Command.create(
                        self._dte_dispatch_line(move, issue_date=issue_date)
                    )
                    for move in self.move_ids.filtered(lambda m: m.quantity > 0)
                ],
            }
        )
        return {
            "type": "ir.actions.act_window",
            "res_model": DISPATCH_MODEL,
            "res_id": dispatch.id,
            "view_mode": "form",
            "target": "current",
        }

    @staticmethod
    def _dte_move_sale_line(move):
        return getattr(move, "sale_line_id", False)

    def _dte_dispatch_line(self, move, issue_date=None):
        values = {
            "product_id": move.product_id.id,
            "description": (move.product_id.display_name or move.name or "")[:80],
            "quantity": move.quantity,
            "uom_id": move.product_uom.id,
        }
        if not self.company_id.dte_dispatch_valued:
            return dict(values, unit_price=0.0, tax_category="unvalued")
        unit_price, taxes = self._dte_line_valuation(move, issue_date=issue_date)
        return dict(
            values,
            unit_price=unit_price,
            tax_category="taxable" if taxes.filtered("amount") else "exempt",
        )

    def _dte_line_valuation(self, move, issue_date=None):
        """Compute the net CLP unit price for ``move.product_uom``."""
        company = self.company_id
        date = issue_date or fields.Date.context_today(self)
        sale_line = self._dte_move_sale_line(move)
        if sale_line:
            taxes = sale_line.tax_id
            source_currency = sale_line.order_id.currency_id or company.currency_id
            source_uom = sale_line.product_uom
            price = sale_line.price_unit * (1.0 - (sale_line.discount or 0.0) / 100.0)
            partner = sale_line.order_id.partner_id
        else:
            taxes = move.product_id.taxes_id
            source_currency = move.product_id.currency_id or company.currency_id
            source_uom = move.product_id.uom_id
            price = move.product_id.lst_price
            partner = self.partner_id
        taxes = taxes.filtered(lambda tax: tax.company_id == company)
        if source_uom and move.product_uom and source_uom != move.product_uom:
            price = source_uom._compute_price(price, move.product_uom)
        if taxes:
            price = taxes.compute_all(
                price,
                currency=source_currency,
                quantity=1.0,
                product=move.product_id,
                partner=partner,
            )["total_excluded"]
        if source_currency != company.currency_id:
            price = source_currency._convert(price, company.currency_id, company, date)
        return price, taxes

    def action_view_dte_dispatch(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": DISPATCH_MODEL,
            "res_id": self.dte_dispatch_ids[:1].id,
            "view_mode": "form",
            "target": "current",
        }
