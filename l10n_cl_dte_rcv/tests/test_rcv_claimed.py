# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from .common import SUPPLIER_RUT, RcvMatchingTestCase


@tagged("post_install", "-at_install")
class TestRcvClaimed(RcvMatchingTestCase):
    """A purchase the RCV lists as claimed is outside the purchase register."""

    def claimed(self, folio):
        sync = self._read(
            [self._section([self._row(folio, SUPPLIER_RUT)], "RECLAMADO")]
        )
        return sync, self._document(sync, folio)

    def test_booked_claimed_purchase_needs_review(self):
        bill = self._bill("1010")
        sync, document = self.claimed(1010)
        self.assertEqual(document.sii_state, "RECLAMADO")
        self.assertEqual(document.reconciliation_state, "review")
        self.assertEqual(document.reconciliation_reason_code, "claimed_document_booked")
        self.assertTrue(document.reconciliation_message)
        self.assertEqual(document.move_id, bill)
        self.assertEqual(bill.dte_rcv_state, "claimed")
        self.assertEqual(bill.dte_rcv_sync_id, sync)

    def test_draft_entry_of_a_claimed_purchase_needs_review(self):
        bill = self._bill("1020", post=False)
        _sync, document = self.claimed(1020)
        self.assertEqual(document.reconciliation_state, "review")
        self.assertEqual(document.reconciliation_reason_code, "claimed_document_booked")
        self.assertEqual(document.move_id, bill)

    def test_unbooked_claimed_purchase_is_not_missing(self):
        _sync, document = self.claimed(1030)
        self.assertEqual(document.reconciliation_state, "matched")
        self.assertEqual(document.reconciliation_reason_code, "claimed_not_booked")
        self.assertFalse(document.move_id)

    def test_reversed_entry_of_a_claimed_purchase_is_settled(self):
        bill = self._bill("1050")
        # A plain reversal journal keeps the test away from the DTE note rules.
        journal = self.env["account.journal"].create(
            {
                "name": "Synthetic reversals",
                "code": "SREV",
                "type": "purchase",
                "company_id": self.company.id,
                "l10n_latam_use_documents": False,
            }
        )
        bill._reverse_moves(
            [
                {
                    "journal_id": journal.id,
                    "l10n_latam_document_type_id": False,
                    "invoice_date": "2026-08-20",
                    "date": "2026-08-20",
                }
            ],
            cancel=True,
        )
        self.assertEqual(bill.payment_state, "reversed")
        sync, document = self.claimed(1050)
        self.assertEqual(document.reconciliation_state, "matched")
        self.assertEqual(document.reconciliation_reason_code, "claimed_not_booked")
        self.assertEqual(document.move_id, bill)
        self.assertEqual(bill.dte_rcv_state, "claimed")
        self.assertEqual(bill.dte_rcv_sync_id, sync)

    def test_registered_and_pending_purchases_keep_their_match(self):
        registered = self._bill("1040")
        pending = self._bill("1041")
        sync = self._read(
            [
                self._section([self._row(1040, SUPPLIER_RUT)]),
                self._section([self._row(1041, SUPPLIER_RUT)], "PENDIENTE"),
            ]
        )
        for folio, bill in ((1040, registered), (1041, pending)):
            document = self._document(sync, folio)
            self.assertEqual(document.reconciliation_state, "matched")
            self.assertEqual(document.reconciliation_reason_code, "fiscal_match")
            self.assertEqual(bill.dte_rcv_state, "matched")
