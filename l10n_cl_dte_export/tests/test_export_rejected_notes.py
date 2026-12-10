# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..services.export_reference_service import ExportReferenceService
from .common import ExportNoteCase

REJECTION_STEPS = (
    ("queued", "sii_request"),
    ("submitted", "sii_response"),
    ("rejected", "status_response"),
)


@tagged("post_install", "-at_install")
class TestExportRejectedNotes(ExportNoteCase):
    """An export note the SII rejected never moved any amount of the export."""

    def _reject(self, document):
        document = document.with_user(self.dte_manager)
        for state, role in REJECTION_STEPS:
            if (state == "queued" and document.preparation_state == "queued") or (
                state == "submitted" and document.fiscal_state != "unknown"
            ):
                continue
            artifact = self.create_artifact(document, role, f"test {state}".encode())
            document.action_record_transition(
                state, f"test_{state}", artifact_id=artifact.id
            )
        self.assertEqual(document.fiscal_state, "rejected")
        return document

    def _remaining(self):
        return str(ExportReferenceService(self.env).remaining_amount(self.root))

    def test_rejected_credit_frees_its_amount(self):
        self._reject(self._issue(self._note("112", 2000)))
        self.assertEqual(self._remaining(), "2469.00")
        self.assertTrue(self._issue(self._note("112", 2000)))
        self.assertEqual(self._remaining(), "469.00")

    def test_rejected_credit_does_not_block_a_whole_cancellation(self):
        self._reject(self._issue(self._note("112", 100)))
        self.assertTrue(self._issue(self._note("112", 2469, correction="1")))

    def test_pending_and_accepted_credits_still_reserve_their_amount(self):
        self._issue(self._note("112", 1000))
        self._accept(self._issue(self._note("112", 1000)))
        self.assertEqual(self._remaining(), "469.00")
        with self.assertRaisesRegex(ValidationError, "exceeds"):
            self._issue(self._note("112", 500))
        with self.assertRaisesRegex(ValidationError, "cancelled whole"):
            self._issue(self._note("112", 2469, correction="1"))
