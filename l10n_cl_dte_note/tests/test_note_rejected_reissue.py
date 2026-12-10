# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from .common import DteNoteTestCase


@tagged("post_install", "-at_install")
class TestNoteRejectedReissue(DteNoteTestCase):
    """Notes follow the DTE that replaced a rejected one."""

    def _process(self, document, scenario):
        submission = (
            self.env["l10n_cl.electronic.submission"]
            .with_user(self.dte_manager)
            .search([("document_id", "=", document.id)])
        )
        submission.demo_scenario = scenario
        submission._job_send_to_sii()
        submission._job_query_sii_status()
        return document

    def _issue(self, move, scenario):
        return self._process(move.with_user(self.dte_manager).issue_dte(), scenario)

    def test_reissued_invoice_is_corrected_against_its_accepted_dte(self):
        self.validate_authorization(document_code="33", folio_start=640, folio_end=645)
        self.create_signing_profile()
        invoice = self.make_invoice()
        rejected = self._issue(invoice, "rejected")
        accepted = self._issue(invoice, "accepted")
        self.assertNotEqual(accepted, rejected)
        credit = self.create_credit_note(invoice, accepted)
        reversal = (
            self.env["account.move.reversal"]
            .with_user(self.dte_manager)
            .create(
                {
                    "move_ids": [(6, 0, [invoice.id])],
                    "date": invoice.invoice_date,
                    "journal_id": invoice.journal_id.id,
                    "reason": "Anulación documentada",
                    "dte_note_operation": "cancel",
                }
            )
        )
        self.assertEqual(reversal._dte_credit_target(invoice), accepted)
        debit = (
            self.env["account.debit.note"]
            .with_user(self.dte_manager)
            .create({"move_ids": [(6, 0, [invoice.id])], "reason": "Ajuste"})
        )
        self.assertEqual(debit._dte_debit_target(invoice), accepted)
        self.assertEqual(credit.dte_note_target_document_id, accepted)

    def test_rejected_credit_note_is_issued_again(self):
        source, target, _snapshot = self.create_accepted_source()
        self.validate_authorization(document_code="61", folio_start=780, folio_end=785)
        self.create_signing_profile()
        note = self.create_credit_note(source, target)
        note.action_post()
        rejected = self._issue(note, "rejected")
        self.assertEqual(rejected.fiscal_state, "rejected")
        reissued = self._issue(note, "accepted")
        self.assertNotEqual(reissued, rejected)
        self.assertEqual(reissued.folio, rejected.folio + 1)
        self.assertEqual(reissued.fiscal_state, "accepted")
        self.assertEqual(reissued.note_target_document_id, target)
        self.assertEqual(note.dte_document_ids, reissued)
