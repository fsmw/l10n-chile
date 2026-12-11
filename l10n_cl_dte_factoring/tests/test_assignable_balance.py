# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import ASSIGNMENT, FactoringTestCase

SII = {"sii": "http://www.sii.cl/SiiDte"}


@tagged("post_install", "-at_install")
class TestAssignableBalance(FactoringTestCase):
    def _create_credit_note(self, invoice, amount=None, post=True, reconcile=False):
        line = invoice.invoice_line_ids[:1]
        price_unit = line.price_unit if amount is None else amount
        note = self.init_invoice(
            "out_refund",
            partner=invoice.partner_id,
            invoice_date=invoice.invoice_date,
            post=False,
            products=[],
        )
        values = {
            "reversed_entry_id": invoice.id,
            "l10n_latam_document_type_id": self.document_types["61"].id,
            "invoice_line_ids": [
                Command.create(
                    {
                        "product_id": line.product_id.id,
                        "name": line.name,
                        "quantity": 1.0,
                        "price_unit": price_unit,
                        "tax_ids": [Command.set(line.tax_ids.ids)],
                    }
                )
            ],
        }
        if "dte_note_target_document_id" in note._fields:
            target = invoice._get_dte_source_documents()[:1]
            values.update(
                {
                    "dte_note_target_document_id": target.id,
                    "dte_note_operation": "cancel" if amount is None else "amount",
                    "dte_note_reason": (
                        "Anula factura" if amount is None else "Rebaja monto"
                    ),
                }
            )
        note.write(values)
        if post:
            note.action_post()
            if not reconcile:
                note.line_ids.remove_move_reconcile()
            elif not note.line_ids.filtered(
                lambda move_line: move_line.account_id.account_type
                == "asset_receivable"
                and move_line.reconciled
            ):
                (invoice.line_ids + note.line_ids).filtered(
                    lambda move_line: move_line.account_id.account_type
                    == "asset_receivable"
                ).reconcile()
        return note

    def _register_partial_payment(self, invoice, amount):
        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"amount": amount, "payment_date": fields.Date.today()})
        )
        wizard.action_create_payments()

    def _sign(self, assignment):
        with patch(ASSIGNMENT + "._aec_timestamp", return_value="2026-11-21T10:00:00"):
            assignment.action_build_aec()

    def test_unreconciled_full_credit_note_blocks_assignment(self):
        self._create_credit_note(self.invoice, post=True, reconcile=False)
        self.invoice.invalidate_recordset()

        self.assertEqual(self.invoice.payment_state, "not_paid")
        self.assertFalse(self.invoice.dte_assignment_available)
        with self.assertRaises(UserError):
            self.new_assignment()

    def test_draft_assignment_cannot_be_signed_after_full_credit_note(self):
        assignment = self.new_assignment()
        self._create_credit_note(self.invoice, post=True, reconcile=False)
        self.invoice.invalidate_recordset()

        with self.assertRaises(UserError):
            self._sign(assignment)

    def test_unreconciled_partial_credit_note_reduces_default_and_limit(self):
        total = int(round(abs(self.invoice.amount_total_signed)))
        note = self._create_credit_note(
            self.invoice,
            amount=self.invoice.invoice_line_ids[:1].price_unit / 4,
            post=True,
            reconcile=False,
        )
        expected = total - int(round(abs(note.amount_total_signed)))
        self.invoice.invalidate_recordset()

        self.assertEqual(self.invoice.payment_state, "not_paid")
        self.assertTrue(self.invoice.dte_assignment_available)
        assignment = self.new_assignment()
        self.assertEqual(assignment.amount, expected)

        assignment.amount = total
        with self.assertRaises(ValidationError):
            self._sign(assignment)

        assignment.amount = expected
        self._sign(assignment)
        root = etree.fromstring(self.aec_bytes(assignment))
        assigned_amount = root.xpath(
            "./sii:DocumentoAEC/sii:Cesiones/sii:Cesion/sii:DocumentoCesion"
            "/sii:MontoCesion/text()",
            namespaces=SII,
        )
        self.assertEqual(assigned_amount, [str(expected)])

    def test_reconciled_partial_credit_note_is_not_double_subtracted(self):
        total = int(round(abs(self.invoice.amount_total_signed)))
        note = self._create_credit_note(
            self.invoice,
            amount=self.invoice.invoice_line_ids[:1].price_unit / 4,
            post=True,
            reconcile=True,
        )
        expected = total - int(round(abs(note.amount_total_signed)))
        self.invoice.invalidate_recordset()

        self.assertEqual(int(round(abs(self.invoice.amount_residual_signed))), expected)
        assignment = self.new_assignment()
        self.assertEqual(assignment.amount, expected)
        self._sign(assignment)
        self.assertEqual(assignment.state, "signed")

    def test_partial_payment_and_credit_note_combine(self):
        total = int(round(abs(self.invoice.amount_total_signed)))
        partial_payment = 200
        self._register_partial_payment(self.invoice, partial_payment)
        note = self._create_credit_note(
            self.invoice,
            amount=self.invoice.invoice_line_ids[:1].price_unit / 4,
            post=True,
            reconcile=False,
        )
        expected = total - partial_payment - int(round(abs(note.amount_total_signed)))
        self.invoice.invalidate_recordset()

        assignment = self.new_assignment()
        self.assertEqual(assignment.amount, expected)

        assignment.amount = expected + 1
        with self.assertRaises(ValidationError):
            self._sign(assignment)

        assignment.amount = expected
        self._sign(assignment)
        self.assertEqual(assignment.state, "signed")

    def test_draft_and_rejected_credit_notes_do_not_reduce_balance(self):
        total = int(round(abs(self.invoice.amount_total_signed)))
        self._create_credit_note(self.invoice, post=False, reconcile=False)
        self.invoice.invalidate_recordset()
        self.assertTrue(self.invoice.dte_assignment_available)

        rejected_note = self._create_credit_note(
            self.invoice, post=True, reconcile=False
        )
        rejected_dte = self.create_document(
            document_code="61", source_move_id=rejected_note.id
        )
        caf_artifact = self.create_artifact(rejected_dte, "caf_source", b"<caf/>")
        rejected_dte.action_record_transition(
            "authorized",
            "test_authorized",
            correlation_key="test-cn-rejected-auth",
            artifact_id=caf_artifact.id,
        )
        rejected_dte.action_record_transition(
            "numbered",
            "test_numbered",
            correlation_key="test-cn-rejected-num",
            folio_number=1,
        )
        snapshot = self.create_artifact(rejected_dte, "source_snapshot", b"{}")
        rejected_dte.action_record_source_snapshot(snapshot.id)
        for state, role in (
            ("prepared", "unsigned_xml"),
            ("signed", "signed_xml"),
            ("queued", "sii_request"),
            ("submitted", "sii_response"),
            ("rejected", "status_response"),
        ):
            artifact = self.create_artifact(rejected_dte, role, b"<xml/>")
            rejected_dte.action_record_transition(
                state, f"test_{state}", artifact_id=artifact.id
            )
        self.invoice.invalidate_recordset()

        self.assertTrue(self.invoice.dte_assignment_available)
        assignment = self.new_assignment()
        self.assertEqual(assignment.amount, total)
