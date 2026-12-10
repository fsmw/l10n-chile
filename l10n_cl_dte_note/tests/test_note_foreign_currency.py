# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command, fields
from odoo.exceptions import ValidationError

from odoo.addons.l10n_cl_dte_note.services.note_reference_service import (
    NoteReferenceService,
)
from odoo.addons.l10n_cl_dte_note.services.note_snapshot import NoteSnapshotService
from odoo.addons.l10n_cl_dte_note.tests.common import DteNoteTestCase

TOTAL_KEYS = ("net", "exempt", "vat", "total")
LATER = "2026-02-10"


class TestNoteForeignCurrency(DteNoteTestCase):
    """Notes on an invoice issued in another currency are issued in pesos."""

    def setUp(self):
        super().setUp()
        self.signing_ready = False
        self.usd = self.env.ref("base.USD").sudo()
        self.usd.write({"active": True, "l10n_cl_short_name": "DOLAR USA"})
        rates = self.env["res.currency.rate"].sudo()
        for day, rate in (("2026-01-01", 950), ("2026-02-01", 1000)):
            rates.create(
                {
                    "name": day,
                    "currency_id": self.usd.id,
                    "company_id": self.company.id,
                    "rate": 1 / rate,
                }
            )

    def _usd_source(self):
        """Accepted USD invoice 33: 3 x 33.33 + VAT at 950 pesos per dollar."""
        move = self.make_invoice("33", post=False)
        move.write({"currency_id": self.usd.id})
        move.invoice_line_ids.write({"quantity": 3, "price_unit": 33.33})
        move.action_post()
        self.assertEqual(move.amount_untaxed_signed, 94991)
        return self.create_accepted_source(move=move)

    def _note(self, source, target, operation="cancel", date=None):
        wizard = (
            self.env["account.move.reversal"]
            .with_user(self.dte_manager)
            .create(
                {
                    "move_ids": [(6, 0, source.ids)],
                    "date": fields.Date.from_string(date) if date else source.date,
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
            document_code="61", folio_start=740, folio_end=745
        )
        note.action_post()
        return NoteSnapshotService().capture_note(note, authorization, 740, "61")

    def _issue(self, note):
        """Compose, sign and validate the DTE against the XSD, then queue it."""
        if not self.signing_ready:
            self.create_signing_profile()
            self.signing_ready = True
        document = note.with_user(self.dte_manager).issue_dte()
        self.assertEqual(document.preparation_state, "queued")
        return document

    @staticmethod
    def _totals(snapshot):
        return {key: snapshot["totals"].get(key) for key in TOTAL_KEYS}

    def test_full_credit_note_is_issued_in_pesos(self):
        source, target, source_snapshot = self._usd_source()

        note = self._note(source, target)
        snapshot = self._capture(note)

        self.assertEqual(note.currency_id, self.usd)
        self.assertEqual(self._totals(snapshot), self._totals(source_snapshot))
        self.assertEqual(
            snapshot["totals"]["total"], str(int(source.amount_total_signed))
        )
        for key in ("subtotal", "unit_price", "quantity"):
            self.assertEqual(
                [line[key] for line in snapshot["lines"]],
                [line[key] for line in source_snapshot["lines"]],
            )

    def test_later_credit_note_keeps_the_invoice_rate(self):
        source, target, source_snapshot = self._usd_source()

        note = self._note(source, target, date=LATER)
        snapshot = self._capture(note)

        self.assertEqual(note.invoice_date, fields.Date.from_string(LATER))
        self.assertNotEqual(note.expected_currency_rate, source.invoice_currency_rate)
        self.assertEqual(note.invoice_currency_rate, source.invoice_currency_rate)
        self.assertEqual(
            sorted(note.line_ids.mapped("balance")),
            sorted(-balance for balance in source.line_ids.mapped("balance")),
        )
        self.assertEqual(self._totals(snapshot), self._totals(source_snapshot))

    def test_later_partial_return_keeps_the_original_unit_price(self):
        source, target, source_snapshot = self._usd_source()
        note = self._note(source, target, operation="return", date=LATER)
        note.invoice_line_ids.filtered("dte_note_origin_line_number").quantity = 1

        snapshot = self._capture(note)

        line = snapshot["lines"][0]
        self.assertEqual(line["quantity"], "1")
        self.assertEqual(line["unit_price"], source_snapshot["lines"][0]["unit_price"])
        self.assertEqual(line["subtotal"], "31664")
        self.assertEqual(
            snapshot["totals"]["total"], str(int(-note.amount_total_signed))
        )
        self._issue(note)

    def test_amount_correction_is_issued_in_pesos(self):
        source, target, _source_snapshot = self._usd_source()
        note = self._note(source, target, operation="amount", date=LATER)
        note.invoice_line_ids.filtered("dte_note_origin_line_number").price_unit = 10

        snapshot = self._capture(note)

        self.assertEqual(snapshot["totals"]["net"], "28500")
        self.assertEqual(snapshot["totals"]["vat"], "5415")
        self.assertEqual(snapshot["totals"]["total"], "33915")
        self._issue(note)

    def test_debit_note_raising_the_price_is_issued_in_pesos(self):
        source, target, _source_snapshot = self._usd_source()
        self.validate_authorization(document_code="56", folio_start=796, folio_end=799)
        wizard = (
            self.env["account.debit.note"]
            .with_user(self.dte_manager)
            .with_context(active_model="account.move", active_ids=source.ids)
            .create(
                {
                    "move_ids": [Command.set(source.ids)],
                    "date": fields.Date.from_string(LATER),
                    "reason": "Aumento de precio",
                    "dte_note_operation": "amount",
                }
            )
        )
        debit = self.env["account.move"].browse(wizard.create_debit()["res_id"])
        source_line = source.invoice_line_ids.filtered("product_id")
        debit.write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": source_line.product_id.id,
                            "quantity": 3,
                            "price_unit": 5,
                            "tax_ids": [Command.set(source_line.tax_ids.ids)],
                            "dte_note_origin_line_number": 1,
                        }
                    )
                ]
            }
        )
        debit.action_post()

        document = self._issue(debit)

        self.assertEqual(debit.invoice_currency_rate, source.invoice_currency_rate)
        snapshot = NoteReferenceService(self.env).read_original_snapshot(document)
        self.assertEqual(snapshot["totals"]["net"], "14250")
        self.assertEqual(
            snapshot["totals"]["total"], str(int(debit.amount_total_signed))
        )

    def test_draft_note_keeps_the_invoice_rate_when_its_date_changes(self):
        source, target, source_snapshot = self._usd_source()
        note = self._note(source, target, date=LATER)

        note.invoice_date = fields.Date.from_string("2026-02-20")

        self.assertEqual(note.invoice_currency_rate, source.invoice_currency_rate)
        snapshot = self._capture(note)
        self.assertEqual(self._totals(snapshot), self._totals(source_snapshot))

    def test_note_with_another_rate_is_refused(self):
        source, target, _source_snapshot = self._usd_source()
        note = self._note(source, target)
        note.invoice_currency_rate = 1 / 1000

        with self.assertRaisesRegex(ValidationError, "exchange rate"):
            self._capture(note)

    def test_usd_credit_note_and_its_debit_cancellation_are_issued(self):
        source, target, _source_snapshot = self._usd_source()
        self.validate_authorization(document_code="61", folio_start=790, folio_end=795)
        self.validate_authorization(document_code="56", folio_start=796, folio_end=799)
        credit = self._note(source, target, date=LATER)
        credit.action_post()
        document = self._issue(credit)
        for state, role in (
            ("submitted", "sii_response"),
            ("accepted", "status_response"),
        ):
            document.action_record_transition(
                state,
                f"test_{state}",
                artifact_id=self.create_artifact(document, role, b"synthetic").id,
            )
        wizard = (
            self.env["account.debit.note"]
            .with_user(self.dte_manager)
            .with_context(active_model="account.move", active_ids=credit.ids)
            .create(
                {
                    "move_ids": [Command.set(credit.ids)],
                    "date": fields.Date.from_string("2026-03-02"),
                    "reason": "Anula nota de credito",
                    "dte_note_operation": "cancel",
                }
            )
        )
        debit = self.env["account.move"].browse(wizard.create_debit()["res_id"])
        self.assertEqual(debit.invoice_currency_rate, source.invoice_currency_rate)
        debit.action_post()

        issued = self._issue(debit)

        self.assertEqual(issued.document_code, "56")
