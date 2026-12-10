# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command
from odoo.tests import tagged

from .common import TaxReportsTestCase


@tagged("post_install", "-at_install")
class TestF29ReceivedPurchaseInvoice(TaxReportsTestCase):
    """A purchase invoice (46) our buyer issued documents our own sale."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.total_retention = cls._sale_tax("Synthetic VAT retained by buyer", -19, 15)
        cls.cattle_retention = cls._sale_tax("Synthetic cattle VAT retained", -8, 32)
        cls.liquor_tax = cls._sale_tax("Synthetic liquor additional tax", 10, 27)
        cls._document("out_invoice", "33", 1000, cls.sale_vat)
        # The folio of a 46 comes from the buyer's CAF; with
        # l10n_cl_dte_purchase_received installed it is entered manually.
        cls._document(
            "out_invoice",
            "46",
            1000,
            cls.sale_vat | cls.total_retention,
            number="501",
        )
        cls._document(
            "out_invoice",
            "46",
            2000,
            cls.sale_vat | cls.cattle_retention | cls.liquor_tax,
            number="502",
        )

    @classmethod
    def _sale_tax(cls, name, amount, sii_code):
        account = cls.company_data["default_account_tax_sale"]

        def repartition():
            return [
                Command.create({"repartition_type": "base"}),
                Command.create({"repartition_type": "tax", "account_id": account.id}),
            ]

        return cls.env["account.tax"].create(
            {
                "name": name,
                "amount": amount,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "l10n_cl_sii_code": sii_code,
                "company_id": cls.company.id,
                "tax_group_id": cls.sale_vat.tax_group_id.id,
                "invoice_repartition_line_ids": repartition(),
                "refund_repartition_line_ids": repartition(),
            }
        )

    def _report(self):
        report = self.env["l10n_cl.f29.report"].create(
            {"company_id": self.company.id, "year": 2026, "month": "8"}
        )
        report.action_compute()
        return report

    def _box(self, report, xmlid):
        box = self.env.ref(f"l10n_cl_dte_tax_reports.f29_box_{xmlid}")
        line = report.line_ids.filtered(lambda line: line.box_id == box)
        self.assertEqual(len(line), 1, xmlid)
        return line.count, line.amount

    def test_total_retention_is_informative(self):
        report = self._report()
        # Line 5: count 515 and net 587, no fiscal debit.
        self.assertEqual(self._box(report, "sale_received46_total"), (1, 1000))

    def test_partial_retention_declares_vat_not_retained(self):
        report = self._report()
        # Line 6: net 720.
        self.assertEqual(self._box(report, "sale_received46_partial_net")[1], 2000)
        # Line 16: count 516 and the VAT the buyer did not retain (380 - 160)
        # in 517; the additional liquor tax is not VAT.
        self.assertEqual(self._box(report, "sale_received46_partial"), (1, 220))

    def test_received_invoices_stay_out_of_issued_invoices(self):
        report = self._report()
        self.assertEqual(self._box(report, "sale_invoice"), (1, 190))
        self.assertEqual(report.total_debits, 190 + 220)
        self.assertEqual(report.ppm_base, 1000 + 1000 + 2000)
