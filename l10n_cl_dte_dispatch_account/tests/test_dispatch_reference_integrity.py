# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .test_dispatch_reference import TestDispatchReference


@tagged("post_install", "-at_install")
class TestDispatchReferenceIntegrity(TestDispatchReference):
    """Linked guide references stay aligned with their guide and invoice."""

    def _reject_guide(self, guide):
        for state, role in (
            ("signed", "signed_xml"),
            ("queued", "sii_request"),
            ("submitted", "sii_response"),
            ("rejected", "status_response"),
        ):
            if guide.preparation_state == state or guide.fiscal_state == state:
                continue
            artifact = self.create_artifact(guide, role, b"<xml/>")
            guide.action_record_transition(
                state, f"test_{state}", artifact_id=artifact.id
            )

    def test_editing_identity_fields_keeps_guide_values(self):
        guide = self._guide()
        invoice = self.make_invoice("33", post=False)
        reference = self.env["l10n_cl.dte.invoice.reference"].create(
            {
                "move_id": invoice.id,
                "dispatch_document_id": guide.id,
                "reason": "Goods delivered",
            }
        )

        reference.write(
            {
                "document_type_id": self.document_types["33"].id,
                "folio": "999",
                "date": "2020-01-01",
                "reason": "Updated reason",
            }
        )

        self.assertEqual(reference.document_type_id.code, "52")
        self.assertEqual(reference.folio, str(guide.folio))
        self.assertEqual(str(reference.date), "2026-11-12")
        self.assertEqual(reference.reason, "Updated reason")

    def test_clearing_dispatch_link_allows_manual_identity(self):
        guide = self._guide()
        invoice = self.make_invoice("33", post=False)
        reference = self.env["l10n_cl.dte.invoice.reference"].create(
            {
                "move_id": invoice.id,
                "dispatch_document_id": guide.id,
                "reason": "Goods delivered",
            }
        )

        reference.write(
            {
                "dispatch_document_id": False,
                "document_type_id": self.document_types["33"].id,
                "folio": "OC-123",
                "date": "2026-11-10",
            }
        )

        self.assertFalse(reference.dispatch_document_id)
        self.assertEqual(reference.document_type_id.code, "33")
        self.assertEqual(reference.folio, "OC-123")
        self.assertEqual(str(reference.date), "2026-11-10")

    def test_rejected_guide_is_refused(self):
        guide = self._guide()
        self._reject_guide(guide)
        invoice = self.make_invoice("33", post=False)

        with self.assertRaises(ValidationError):
            self.env["l10n_cl.dte.invoice.reference"].create(
                {
                    "move_id": invoice.id,
                    "dispatch_document_id": guide.id,
                    "reason": "Goods delivered",
                }
            )

    def test_changing_invoice_partner_rechecks_dispatch_customer(self):
        guide = self._guide()
        invoice = self.make_invoice("33", post=False)
        self.env["l10n_cl.dte.invoice.reference"].create(
            {
                "move_id": invoice.id,
                "dispatch_document_id": guide.id,
                "reason": "Goods delivered",
            }
        )
        other = self.receiver.copy({"name": "Other customer", "vat": "76086428-5"})

        with self.assertRaises(ValidationError):
            invoice.write({"partner_id": other.id})
