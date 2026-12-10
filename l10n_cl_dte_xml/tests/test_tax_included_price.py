from decimal import Decimal

from lxml import etree

from odoo import Command

from odoo.addons.l10n_cl_dte_xml.services.xml_composer import SII_NAMESPACE

from .common import DteInvoiceTestCase

NS = {"s": SII_NAMESPACE}


class TestTaxIncludedPrice(DteInvoiceTestCase):
    """PrcItem is a net price even when the sale tax is price-included."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tax_19_included = cls.tax_19.sudo().copy(
            {
                "name": "Synthetic Chile VAT 19% included",
                "price_include_override": "tax_included",
            }
        )

    def _included_invoice(self, quantity, price_unit, discount=0.0):
        invoice = self.make_invoice(post=False)
        invoice.invoice_line_ids.write(
            {
                "quantity": quantity,
                "price_unit": price_unit,
                "discount": discount,
                "tax_ids": [(6, 0, self.tax_19_included.ids)],
            }
        )
        invoice.action_post()
        return invoice

    def _detail(self, invoice):
        snapshot, authorization = self.capture(invoice)
        root = etree.fromstring(self.validate_composed_xml(snapshot, authorization))
        detail = root.find(".//s:Detalle", NS)
        return snapshot, {
            name: detail.findtext(f"s:{name}", namespaces=NS)
            for name in ("QtyItem", "PrcItem", "DescuentoMonto", "MontoItem")
        }

    def test_tax_included_line_issues_its_net_unit_price(self):
        invoice = self._included_invoice(2, 1190, discount=10)
        self.assertEqual(invoice.amount_untaxed, 1800)
        snapshot, detail = self._detail(invoice)
        self.assertEqual(Decimal(detail["PrcItem"]), Decimal("1000"))
        self.assertEqual(detail["DescuentoMonto"], "200")
        self.assertEqual(detail["MontoItem"], "1800")
        self.assertEqual(snapshot["totals"]["net"], "1800")
        self.assertEqual(snapshot["totals"]["total"], str(int(invoice.amount_total)))

    def test_tax_included_line_amount_matches_price_times_quantity(self):
        invoice = self._included_invoice(3, 1000)
        _snapshot, detail = self._detail(invoice)
        line_amount = Decimal(detail["QtyItem"]) * Decimal(detail["PrcItem"])
        self.assertEqual(
            detail["MontoItem"], str(int(-invoice.invoice_line_ids.balance))
        )
        self.assertLess(abs(line_amount - Decimal(detail["MontoItem"])), 1)

    def test_free_tax_included_line_issues_its_net_list_price(self):
        invoice = self.make_invoice(post=False)
        product_line = invoice.invoice_line_ids
        product_line.write({"tax_ids": [Command.set(self.tax_19_included.ids)]})
        invoice.write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": product_line.product_id.id,
                            "quantity": 1,
                            "price_unit": 1190,
                            "discount": 100,
                            "tax_ids": [Command.set(self.tax_19_included.ids)],
                        }
                    )
                ]
            }
        )
        invoice.action_post()
        snapshot, authorization = self.capture(invoice)
        root = etree.fromstring(self.validate_composed_xml(snapshot, authorization))
        free = root.findall(".//s:Detalle", NS)[1]
        self.assertEqual(Decimal(free.findtext("s:PrcItem", namespaces=NS)), 1000)
        self.assertEqual(free.findtext("s:DescuentoMonto", namespaces=NS), "1000")
        self.assertEqual(free.findtext("s:MontoItem", namespaces=NS), "0")

    def test_tax_excluded_line_keeps_its_price(self):
        invoice = self.make_invoice(post=False)
        invoice.invoice_line_ids.write({"quantity": 3, "price_unit": 1234.5})
        invoice.action_post()
        _snapshot, detail = self._detail(invoice)
        self.assertEqual(Decimal(detail["PrcItem"]), Decimal("1234.5"))
