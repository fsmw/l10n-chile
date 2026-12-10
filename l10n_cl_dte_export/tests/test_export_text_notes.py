# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..services.export_reference_service import ExportReferenceService
from .common import ExportNoteCase

TEXT = "2"


@tagged("post_install", "-at_install")
class TestExportTextNotes(ExportNoteCase):
    """A text correction 112 fixes wording only and never carries an amount."""

    def _remaining(self):
        return str(ExportReferenceService(self.env).remaining_amount(self.root))

    def _wizard_draft(self):
        action = (
            self.env["l10n_cl.dte.export.adjustment.wizard"]
            .with_user(self.dte_manager)
            .create(
                {
                    "move_id": self.root.source_move_id.id,
                    "reason": "Wrong buyer address",
                    "correction": TEXT,
                }
            )
            .action_create_note()
        )
        return self.env["account.move"].browse(action["res_id"])

    def test_text_correction_with_an_amount_is_refused(self):
        note = self._note("112", 1000, correction=TEXT)
        with self.assertRaisesRegex(ValidationError, "text correction"):
            self._issue(note)
        self.assertFalse(note.dte_document_ids)
        self.assertEqual(self._remaining(), "2469.00")

    def test_text_correction_cannot_credit_beyond_the_export(self):
        note = self._note("112", 5000, correction=TEXT)
        with self.assertRaisesRegex(ValidationError, "text correction"):
            self._issue(note)

    def test_priced_wizard_draft_is_refused(self):
        note = self._wizard_draft()
        note.invoice_line_ids.write({"price_unit": 300})
        note.action_post()
        self.assertGreater(note.amount_total, 0)
        with self.assertRaisesRegex(ValidationError, "text correction"):
            self._issue(note)

    def test_zero_text_correction_keeps_the_export_capacity(self):
        note = self._wizard_draft()
        note.action_post()
        self.assertTrue(self._issue(note))
        self.assertEqual(self._remaining(), "2469.00")
        self.assertTrue(self._issue(self._note("112", 2469, correction="1")))
