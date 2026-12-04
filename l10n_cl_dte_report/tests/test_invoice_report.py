# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import DteReportTestCase


@tagged("post_install", "-at_install")
class TestInvoiceReport(DteReportTestCase):
    """The standard invoice PDF carries the SII stamp and the DTE folio."""

    def test_purchase_credit_print_uses_signed_totals_and_reference(self):
        from lxml import etree

        xml = etree.fromstring(b"""<Documento xmlns="http://www.sii.cl/SiiDte">
          <Encabezado><Totales><MntNeto>10000</MntNeto><IVA>1900</IVA>
            <MntTotal>10000</MntTotal></Totales></Encabezado>
          <Referencia><TpoDocRef>46</TpoDocRef><FolioRef>11</FolioRef>
            <FchRef>2026-12-03</FchRef><CodRef>1</CodRef>
            <RazonRef>Anulacion</RazonRef></Referencia></Documento>""")
        values = self.env["account.move"]._purchase_credit_print_values(xml)
        amounts = values["signed_amounts"]
        self.assertEqual(amounts["subtotal_amount_taxable"], 10000)
        self.assertEqual(amounts["vat_amount"], 1900)
        self.assertIsInstance(amounts["total_amount"], int)
        self.assertEqual(values["signed_references"][0]["folio"], "11")

    def test_liquidation_separates_gross_sales_from_agent_charges(self):
        from lxml import etree

        xml = etree.fromstring(b'''<Liquidacion xmlns="http://www.sii.cl/SiiDte">
          <Encabezado><Totales><MntNeto>120000</MntNeto><TasaIVA>19.00</TasaIVA>
          <IVA>22800</IVA><Comisiones><ValComNeto>12000</ValComNeto>
          <ValComIVA>2280</ValComIVA></Comisiones><MntTotal>128520</MntTotal>
          </Totales></Encabezado></Liquidacion>''')
        values = self.env['account.move']._liquidation_print_values(xml)
        self.assertEqual(values['signed_amounts']['subtotal_amount_taxable'], 120000)
        self.assertEqual(values['signed_amounts']['vat_percent'], '19')
        self.assertEqual([v for _, v in values['liquidation_charges']], [12000, 0, 2280])
        self.assertEqual(values['signed_amounts']['total_amount'], 128520)

    def _render(self, invoice):
        html, _format = self.env["ir.actions.report"]._render_qweb_html(
            "account.report_invoice", invoice.ids
        )
        return html.decode()

    def test_issued_invoice_prints_the_stamp_and_the_sii_folio(self):
        document = self.create_signed_document(folio_start=730)
        invoice = document.source_move_id
        html = self._render(invoice)
        self.assertIn('name="dte_stamp"', html)
        self.assertIn("data:image/png;base64,", html)
        self.assertIn("Timbre Electrónico SII", html)
        self.assertIn(str(document.folio), html)
        values = invoice._get_dte_print_values()
        self.assertEqual(values["folio"], document.folio)
        self.assertTrue(values["is_demo"])

    def test_invoice_without_dte_prints_without_stamp(self):
        invoice = self.make_invoice()
        self.assertEqual(invoice._get_dte_print_values(), {})
        self.assertNotIn('name="dte_stamp"', self._render(invoice))

    def test_fiscal_print_requires_acceptance_and_renders_two_copies(self):
        # The generic accounting fixture has no Chilean withholding groups.
        for name in ("tax_group_ila", "tax_group_retenciones"):
            if not self.env["account.chart.template"].with_company(
                self.company
            ).ref(name, raise_if_not_found=False):
                group = self.env["account.tax.group"].sudo().create(
                    {"name": name, "company_id": self.company.id}
                )
                self.env["ir.model.data"].sudo().create(
                    {
                        "module": "account",
                        "name": f"{self.company.id}_{name}",
                        "model": group._name,
                        "res_id": group.id,
                    }
                )
        document = self.create_signed_document(folio_start=740)
        invoice = document.source_move_id
        self.assertTrue(invoice.dte_fiscal_print_required)
        self.assertFalse(invoice.dte_fiscal_print_ready)
        with self.assertRaises(UserError):
            invoice.action_print_pdf()
        with self.assertRaises(UserError):
            self.env["ir.actions.report"]._render_qweb_html(
                "l10n_cl_dte_report.fiscal_invoice_pdf", invoice.ids
            )
        submission = self.env["l10n_cl.electronic.submission"].search(
            [("document_id", "=", document.id)], limit=1
        )
        submission._job_send_to_sii()
        self.assertFalse(invoice.dte_fiscal_print_ready)
        submission._job_query_sii_status()
        self.assertEqual(document.fiscal_state, "accepted")
        self.assertTrue(invoice.dte_fiscal_print_ready)
        action = invoice.action_print_pdf()
        self.assertEqual(action["report_name"], "l10n_cl_dte_report.fiscal_invoice_pdf")
        html = self.env["ir.actions.report"]._render_qweb_html(
            action["report_name"], invoice.ids
        )[0].decode()
        self.assertEqual(html.count('name="dte_stamp"'), 2)
        self.assertEqual(html.count('name="dte_receipt_acknowledgement"'), 1)
        self.assertIn("CEDIBLE", html)
