# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from decimal import Decimal

from odoo.addons.l10n_cl_dte_note.services.note_snapshot import NoteSnapshotService
from odoo.addons.l10n_cl_dte_note.tests.common import DteNoteTestCase

TOTAL_KEYS = ("net", "exempt", "vat", "total")


class TestNoteTaxIncludedPrice(DteNoteTestCase):
    """Notes on a tax-included invoice issue net unit prices."""

    def setUp(self):
        super().setUp()
        self.signing_ready = False
        self.tax_19_included = self.tax_19.sudo().copy(
            {
                "name": "Synthetic Chile VAT 19% included",
                "price_include_override": "tax_included",
            }
        )

    def _included_source(self):
        """Accepted invoice 33: 2 x 1190 VAT included, 10% off (net 1800)."""
        move = self.make_invoice("33", post=False)
        move.invoice_line_ids.write(
            {
                "quantity": 2,
                "price_unit": 1190,
                "discount": 10,
                "tax_ids": [(6, 0, self.tax_19_included.ids)],
            }
        )
        move.action_post()
        self.assertEqual(move.amount_untaxed, 1800)
        return self.create_accepted_source(move=move)

    def _note(self, source, target, operation="cancel"):
        wizard = (
            self.env["account.move.reversal"]
            .with_user(self.dte_manager)
            .create(
                {
                    "move_ids": [(6, 0, source.ids)],
                    "date": source.date,
                    "journal_id": source.journal_id.id,
                    "reason": "Corrección sintética",
                    "dte_note_operation": operation,
                }
            )
        )
        wizard.reverse_moves()
        note = wizard.new_move_ids.ensure_one()
        note.with_user(self.dte_manager).write(
            {
                "l10n_latam_document_type_id": self.document_types["61"].id,
                "dte_note_target_document_id": target.id,
                "dte_note_operation": operation,
                "dte_note_reason": "Corrección sintética",
            }
        )
        return note

    def _capture(self, note):
        authorization = self.validate_authorization(
            document_code="61", folio_start=760, folio_end=765
        )
        note.action_post()
        return NoteSnapshotService().capture_note(note, authorization, 760, "61")

    def _issue(self, note):
        if not self.signing_ready:
            self.create_signing_profile()
            self.signing_ready = True
        document = note.with_user(self.dte_manager).issue_dte()
        self.assertEqual(document.preparation_state, "queued")
        return document

    def assertLineAddsUp(self, line):
        quantity = Decimal(line["quantity"])
        gross = quantity * Decimal(line["unit_price"])
        discount = gross * Decimal(line.get("discount_percent") or 0) / 100
        self.assertLess(abs(gross - discount - Decimal(line["subtotal"])), 1)

    def test_full_credit_note_issues_the_net_unit_price(self):
        source, target, source_snapshot = self._included_source()

        snapshot = self._capture(self._note(source, target))

        self.assertEqual(source_snapshot["lines"][0]["unit_price"], "1000")
        for key in ("subtotal", "unit_price", "quantity", "discount_percent"):
            self.assertEqual(
                [line[key] for line in snapshot["lines"]],
                [line[key] for line in source_snapshot["lines"]],
            )
        self.assertEqual(
            {key: snapshot["totals"].get(key) for key in TOTAL_KEYS},
            {key: source_snapshot["totals"].get(key) for key in TOTAL_KEYS},
        )

    def test_partial_return_keeps_the_net_unit_price(self):
        source, target, _source_snapshot = self._included_source()
        note = self._note(source, target, operation="return")
        note.invoice_line_ids.filtered("dte_note_origin_line_number").quantity = 1

        snapshot = self._capture(note)

        line = snapshot["lines"][0]
        self.assertEqual(line["unit_price"], "1000")
        self.assertEqual(line["subtotal"], "900")
        self.assertLineAddsUp(line)
        self._issue(note)

    def test_amount_correction_issues_a_net_unit_price(self):
        source, target, _source_snapshot = self._included_source()
        note = self._note(source, target, operation="amount")
        note.invoice_line_ids.filtered("dte_note_origin_line_number").price_unit = 595

        snapshot = self._capture(note)

        line = snapshot["lines"][0]
        self.assertEqual(line["subtotal"], "900")
        self.assertLineAddsUp(line)
        self.assertEqual(snapshot["totals"]["net"], "900")
        self._issue(note)
