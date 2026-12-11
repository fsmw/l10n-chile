# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from ..services.rcv_matcher import RcvMatcher
from .common import CUSTOMER_RUT, SUPPLIER_RUT, RcvMatchingTestCase


@tagged("post_install", "-at_install")
class TestRcvDraftEntry(RcvMatchingTestCase):
    """Draft journal entries stay in review until posted; never matched."""

    def test_draft_bill_goes_to_review_until_posted(self):
        bill = self._bill("951", post=False)
        sync = self._read([self._section([self._row(951, SUPPLIER_RUT)])])
        document = self._document(sync, 951)

        self.assertEqual(document.move_id, bill)
        self.assertEqual(document.tax_comparison_state, "matched")
        self.assertEqual(document.reconciliation_state, "review")
        self.assertEqual(document.reconciliation_reason_code, "move_not_posted")

        bill.action_post()
        RcvMatcher(self.env).reconcile(document)

        self.assertEqual(document.reconciliation_state, "matched")
        self.assertEqual(document.reconciliation_reason_code, "fiscal_match")

    def test_draft_bill_with_amount_diff_still_reports_amount_diff(self):
        bill = self._bill("952", net=2000, post=False)
        sync = self._read([self._section([self._row(952, SUPPLIER_RUT)])])
        document = self._document(sync, 952)

        self.assertEqual(document.move_id, bill)
        self.assertEqual(document.reconciliation_state, "amount_diff")
        self.assertEqual(document.reconciliation_reason_code, "fiscal_amount_mismatch")

    def test_draft_customer_invoice_goes_to_review_until_posted(self):
        invoice = self._invoice()
        folio = int(invoice.l10n_latam_document_number)
        invoice.button_draft()
        sync = self._read(
            [self._section([self._row(folio, CUSTOMER_RUT)])], operation="sale"
        )
        document = self._document(sync, folio)

        self.assertEqual(document.move_id, invoice)
        self.assertEqual(document.reconciliation_state, "review")
        self.assertEqual(document.reconciliation_reason_code, "move_not_posted")

        invoice.action_post()
        RcvMatcher(self.env).reconcile(document)

        self.assertEqual(document.reconciliation_state, "matched")
        self.assertNotEqual(document.reconciliation_reason_code, "move_not_posted")
