# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from types import SimpleNamespace
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestDispatchPricing(TransactionCase):
    """Dispatch lines from stock pickings are valued as net CLP per move UoM."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.groups_id |= cls.env.ref("l10n_cl_dte_core.group_dte_user")
        cls.company = cls.env.company
        cls.clp = cls.env.ref("base.CLP")
        cls.clp.active = True
        cls.usd = cls.env.ref("base.USD")
        cls.usd.active = True
        cls.company.currency_id = cls.clp
        cls.customer = cls.env["res.partner"].create(
            {"name": "Cliente Valorizado", "street": "Destino 789", "city": "Santiago"}
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.uom_unit = cls.env.ref("uom.product_uom_unit")
        cls.uom_dozen = cls.env.ref("uom.product_uom_dozen")
        cls.tax_19_included = cls.env["account.tax"].create(
            {
                "name": "IVA 19% Incluido Test",
                "amount": 19.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include_override": "tax_included",
                "company_id": cls.company.id,
            }
        )

    def _delivery(self, product, quantity=3, uom=None):
        move_uom = uom or product.uom_id
        picking = self.env["stock.picking"].create(
            {
                "partner_id": self.customer.id,
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.warehouse.lot_stock_id.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                "move_ids": [
                    Command.create(
                        {
                            "name": product.name,
                            "product_id": product.id,
                            "product_uom_qty": quantity,
                            "product_uom": move_uom.id,
                            "location_id": self.warehouse.lot_stock_id.id,
                            "location_dest_id": self.env.ref(
                                "stock.stock_location_customers"
                            ).id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.move_ids.quantity = quantity
        picking.move_ids.picked = True
        picking.button_validate()
        return picking

    def test_tax_included_product_price_becomes_net_unit_price(self):
        product = self.env["product.product"].create(
            {
                "name": "Producto IVA Incluido",
                "type": "consu",
                "lst_price": 1190,
                "taxes_id": [Command.set([self.tax_19_included.id])],
            }
        )
        picking = self._delivery(product, quantity=2)

        action = picking.action_create_dte_dispatch()
        dispatch = self.env["l10n_cl.dte.dispatch"].browse(action["res_id"])

        self.assertEqual(dispatch.line_ids.tax_category, "taxable")
        self.assertEqual(dispatch.line_ids.unit_price, 1000)

    def test_move_uom_different_from_product_uom_adjusts_unit_price(self):
        product = self.env["product.product"].create(
            {
                "name": "Docena Exenta",
                "type": "consu",
                "uom_id": self.uom_dozen.id,
                "uom_po_id": self.uom_dozen.id,
                "lst_price": 12000,
                "taxes_id": [Command.clear()],
            }
        )
        picking = self._delivery(product, quantity=3, uom=self.uom_unit)

        action = picking.action_create_dte_dispatch()
        dispatch = self.env["l10n_cl.dte.dispatch"].browse(action["res_id"])

        self.assertEqual(dispatch.line_ids.tax_category, "exempt")
        self.assertEqual(dispatch.line_ids.quantity, 3)
        self.assertEqual(dispatch.line_ids.unit_price, 1000)

    def test_sale_line_applies_discount_tax_included_currency_and_uom(self):
        today = fields.Date.context_today(self.company)
        self.env["res.currency.rate"].search(
            [
                ("currency_id", "=", self.usd.id),
                ("company_id", "=", self.company.id),
                ("name", "=", today),
            ]
        ).unlink()
        self.env["res.currency.rate"].create(
            {
                "currency_id": self.usd.id,
                "company_id": self.company.id,
                "name": today,
                "inverse_company_rate": 1000.0,
            }
        )
        product = self.env["product.product"].create(
            {
                "name": "Equipo USD",
                "type": "consu",
                "uom_id": self.uom_unit.id,
                "uom_po_id": self.uom_unit.id,
                "lst_price": 500,
                "taxes_id": [Command.clear()],
            }
        )
        picking = self._delivery(product, quantity=2, uom=self.uom_unit)
        # 178.50 USD/dozen * (1 - 20%) = 142.80 USD/dozen = 11.90 USD/unit
        # tax-included 19% -> 10.00 USD net/unit * 1000 CLP/USD = 10000 CLP/unit
        fake_sale_line = SimpleNamespace(
            price_unit=178.50,
            discount=20.0,
            tax_id=self.tax_19_included,
            product_uom=self.uom_dozen,
            order_id=SimpleNamespace(
                currency_id=self.usd,
                partner_id=self.customer,
            ),
        )
        with patch.object(
            type(picking), "_dte_move_sale_line", return_value=fake_sale_line
        ):
            action = picking.action_create_dte_dispatch()
        dispatch = self.env["l10n_cl.dte.dispatch"].browse(action["res_id"])

        self.assertEqual(dispatch.line_ids.tax_category, "taxable")
        self.assertEqual(dispatch.line_ids.unit_price, 10000)

    def test_exempt_sale_line_preserves_exempt_category_and_discount(self):
        product = self.env["product.product"].create(
            {
                "name": "Insumo Exento",
                "type": "consu",
                "lst_price": 5000,
                "taxes_id": [Command.clear()],
            }
        )
        picking = self._delivery(product, quantity=1)
        fake_sale_line = SimpleNamespace(
            price_unit=5000.0,
            discount=10.0,
            tax_id=self.env["account.tax"],
            product_uom=self.uom_unit,
            order_id=SimpleNamespace(
                currency_id=self.clp,
                partner_id=self.customer,
            ),
        )
        with patch.object(
            type(picking), "_dte_move_sale_line", return_value=fake_sale_line
        ):
            action = picking.action_create_dte_dispatch()
        dispatch = self.env["l10n_cl.dte.dispatch"].browse(action["res_id"])

        self.assertEqual(dispatch.line_ids.tax_category, "exempt")
        self.assertEqual(dispatch.line_ids.unit_price, 4500)
