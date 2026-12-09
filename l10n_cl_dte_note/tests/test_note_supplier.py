# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_note.tests.common import DteNoteTestCase


@tagged("post_install", "-at_install")
class TestSupplierNotes(DteNoteTestCase):
    """Credit and debit notes received from suppliers are booked as is."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.supplier = cls.env["res.partner"].create(
            {
                "name": "Proveedor Sintetico",
                "vat": "11111111-1",
                "country_id": cls.chile.id,
                "l10n_cl_sii_taxpayer_type": "1",
                "street": "Calle Proveedor 300",
                "city": "Santiago",
            }
        )

    def supplier_note(self, move_type, code, number):
        note = self.init_invoice(
            move_type,
            partner=self.supplier,
            invoice_date="2026-01-15",
            post=False,
            products=[self.product_a],
            taxes=[self.tax_purchase_a],
        )
        note.l10n_latam_document_type_id = self.document_types[code]
        note.l10n_latam_document_number = number
        return note

    def test_supplier_notes_post_without_a_referenced_dte(self):
        for move_type, code in (("in_refund", "61"), ("in_invoice", "56")):
            with self.subTest(code=code):
                note = self.supplier_note(move_type, code, f"7{code}")
                note.action_post()
                self.assertEqual(note.state, "posted")
                self.assertFalse(note.dte_note_target_document_id)
                self.assertFalse(note.dte_issuance_available)

    def test_supplier_note_operation_still_needs_a_referenced_dte(self):
        note = self.supplier_note("in_refund", "61", "861")
        with self.assertRaisesRegex(
            ValidationError, "operation and reason require a referenced DTE"
        ):
            note.write({"dte_note_operation": "cancel", "dte_note_reason": "Anula"})
