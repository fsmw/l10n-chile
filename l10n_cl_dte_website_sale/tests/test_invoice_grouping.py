# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command
from odoo.tests import tagged

from .test_checkout_document import CUSTOMER_RUT, TestCheckoutDocument


@tagged("post_install", "-at_install")
class TestWebsiteInvoiceGrouping(TestCheckoutDocument):
    def _identified_customer(self):
        return self.env["res.partner"].create(
            {
                **self._address_values(self.chile),
                "name": "Empresa Cliente Sintetica SpA",
                "is_company": True,
                "vat": CUSTOMER_RUT,
                "l10n_latam_identification_type_id": self.env.ref("l10n_cl.it_RUT").id,
                "l10n_cl_sii_taxpayer_type": "1",
                "l10n_cl_activity_description": "Servicios comerciales",
            }
        )

    def _backoffice_order(self, partner, product=None):
        return (
            self.env["sale.order"]
            .with_company(self.company)
            .create(
                {
                    "partner_id": partner.id,
                    "company_id": self.company.id,
                    "order_line": [
                        Command.create(
                            {"product_id": (product or self.taxable_product).id}
                        )
                    ],
                }
            )
        )

    def test_consolidated_invoicing_splits_boleta_and_factura_for_same_customer(self):
        partner = self._identified_customer()
        boleta_order = self._cart(partner=partner)
        boleta_order._l10n_cl_dte_set_checkout_choice({"kind": "boleta"})
        factura_order = self._cart(partner=partner)
        factura_order._l10n_cl_dte_set_checkout_choice(
            {
                "kind": "factura",
                "vat": CUSTOMER_RUT,
                "name": partner.name,
                "activity": partner.l10n_cl_activity_description,
            }
        )
        orders = boleta_order | factura_order
        orders.action_confirm()

        moves = orders._create_invoices(grouped=False)

        self.assertEqual(len(moves), 2)
        by_code = {move.l10n_latam_document_type_id.code: move for move in moves}
        self.assertEqual(set(by_code), {"39", "33"})
        self.assertEqual(
            by_code["39"].invoice_line_ids.sale_line_ids.order_id, boleta_order
        )
        self.assertEqual(
            by_code["33"].invoice_line_ids.sale_line_ids.order_id, factura_order
        )

    def test_consolidated_invoicing_splits_taxable_and_exempt_boletas(self):
        partner = self._identified_customer()
        taxable_order = self._cart(product=self.taxable_product, partner=partner)
        taxable_order._l10n_cl_dte_set_checkout_choice({"kind": "boleta"})
        exempt_order = self._cart(product=self.exempt_product, partner=partner)
        exempt_order._l10n_cl_dte_set_checkout_choice({"kind": "boleta"})
        orders = taxable_order | exempt_order
        orders.action_confirm()

        moves = orders._create_invoices(grouped=False)

        self.assertEqual(len(moves), 2)
        self.assertEqual(
            set(moves.mapped("l10n_latam_document_type_id.code")), {"39", "41"}
        )

    def test_consolidated_invoicing_splits_website_and_backoffice_orders(self):
        partner = self._identified_customer()
        web_order = self._cart(partner=partner)
        web_order._l10n_cl_dte_set_checkout_choice({"kind": "boleta"})
        backoffice_order = self._backoffice_order(partner)
        orders = web_order | backoffice_order
        orders.action_confirm()

        moves = orders._create_invoices(grouped=False)

        self.assertEqual(len(moves), 2)
        web_move = moves.filtered(
            lambda m: web_order in m.invoice_line_ids.sale_line_ids.order_id
        )
        backoffice_move = moves - web_move
        self.assertEqual(web_move.l10n_latam_document_type_id.code, "39")
        self.assertTrue(backoffice_move.l10n_latam_document_type_id)
        self.assertEqual(backoffice_move.l10n_latam_document_type_id.code, "33")

    def test_consolidated_invoicing_keeps_matching_facturas_grouped(self):
        partner = self._identified_customer()
        choice = {
            "kind": "factura",
            "vat": CUSTOMER_RUT,
            "name": partner.name,
            "activity": partner.l10n_cl_activity_description,
        }
        first = self._cart(partner=partner)
        first._l10n_cl_dte_set_checkout_choice(choice)
        second = self._cart(partner=partner)
        second._l10n_cl_dte_set_checkout_choice(choice)
        orders = first | second
        orders.action_confirm()

        moves = orders._create_invoices(grouped=False)

        self.assertEqual(len(moves), 1)
        self.assertEqual(moves.l10n_latam_document_type_id.code, "33")
        self.assertEqual(moves.invoice_line_ids.sale_line_ids.order_id, orders)
