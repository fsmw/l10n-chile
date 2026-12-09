# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from types import SimpleNamespace

from lxml import etree

from odoo import fields
from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

from .common import LiquidationTestCase


@tagged("post_install", "-at_install")
class TestLiquidationTaxDomain(LiquidationTestCase):
    """The bill form offers the taxes each settlement invoice line needs."""

    def line_tax_domain(self):
        arch = self.env["account.move"].get_view(view_type="form")["arch"]
        nodes = etree.fromstring(arch).xpath(
            "//field[@name='invoice_line_ids']/list/field[@name='tax_ids']"
        )
        self.assertEqual(len(nodes), 1)
        return nodes[0].get("domain")

    def draft(self, code, move_type="in_invoice"):
        move = self.env["account.move"].create(
            {
                "move_type": move_type,
                "partner_id": self.principal.id,
                "invoice_date": fields.Date.from_string("2026-01-15"),
            }
        )
        move.l10n_latam_document_type_id = self.document_types[code]
        return move

    def offered(self, move, charge=False):
        """Return the taxes the line's tax field offers, as the client would."""
        parent = SimpleNamespace(
            dte_document_type_code=move.dte_document_type_code,
            invoice_filter_type_domain=move.invoice_filter_type_domain,
            company_id=move.company_id.id,
            tax_country_id=move.tax_country_id.id,
        )
        domain = safe_eval(
            self.line_tax_domain(),
            {"parent": parent, "dte_liquidation_charge": charge},
        )
        return self.env["account.tax"].search(domain)

    def test_43_charge_line_offers_sales_vat(self):
        taxes = self.offered(self.draft("43"), charge="C")
        self.assertIn(self.sale_vat, taxes)
        self.assertNotIn(self.purchase_vat, taxes)

    def test_43_operation_line_offers_purchase_vat(self):
        taxes = self.offered(self.draft("43"))
        self.assertIn(self.purchase_vat, taxes)
        self.assertNotIn(self.sale_vat, taxes)

    def test_other_documents_keep_their_tax_use(self):
        bill_taxes = self.offered(self.draft("33"), charge="C")
        self.assertIn(self.purchase_vat, bill_taxes)
        self.assertNotIn(self.sale_vat, bill_taxes)
        invoice_taxes = self.offered(self.draft("33", "out_invoice"))
        self.assertIn(self.sale_vat, invoice_taxes)
        self.assertNotIn(self.purchase_vat, invoice_taxes)
