# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import hashlib
import io
import re
from unittest.mock import patch

from pypdf import PdfReader

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.report_sample import _extract_ted_bytes
from ..report.dte_document_report import ted_barcode_codewords
from .common import NoteSampleCase


@tagged("post_install", "-at_install")
class TestNoteReport(NoteSampleCase):
    def _check_pdf(self, sample, note, label):
        sample = sample.with_context(force_report_rendering=True)
        artifacts = sample.document_id.artifact_ids
        original = {item.id: (item.sha256, item.content) for item in artifacts}
        signed_xml = sample._get_signed_xml()
        with patch(
            "odoo.addons.l10n_cl_dte_report.report.dte_document_report"
            ".ted_barcode_codewords",
            wraps=ted_barcode_codewords,
        ) as barcode_encoder:
            values = self.env[
                "report.l10n_cl_dte_report.dte_print_sample"
            ]._get_report_values(sample.ids)["sample_data"][sample.id]
            barcode_encoder.assert_called_once_with(
                re.sub(rb">\n[ \t]*<", b"><", _extract_ted_bytes(signed_xml))
            )
        reference = values["references"][0]
        self.assertEqual(
            reference["folio"], str(note.dte_note_target_document_id.folio)
        )
        self.assertEqual(
            reference["document_code"], note.dte_note_target_document_id.document_code
        )
        self.assertEqual(reference["reason"], note.dte_note_reason)
        self.assertEqual(
            reference["date"], str(note.dte_note_target_move_id.invoice_date)
        )
        self.assertEqual(
            reference["code"], "1" if note.dte_note_operation == "cancel" else "3"
        )
        self.assertEqual(values["total"], str(int(note.amount_total)))
        sample.action_generate_pdf()
        pdf_bytes = base64.b64decode(sample.pdf_content)
        pdf = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(pdf.pages), 1)
        self.assertAlmostEqual(
            float(pdf.pages[0].mediabox.width) * 25.4 / 72, 210, delta=1
        )
        text = " ".join(pdf.pages[0].extract_text().split())
        self.assertNotIn(note.name, text)
        reference_date = fields.Date.to_date(reference["date"])
        for expected in (
            label.upper(),
            "Documento de referencia",
            reference["folio"],
            reference_date.strftime("%d/%m/%Y"),
            reference["reason"],
            note._dte_report_format_amount(note.amount_total, note.currency_id),
        ):
            self.assertIn(expected, text)
        self.assertEqual(sample.pdf_sha256, hashlib.sha256(pdf_bytes).hexdigest())
        artifacts.invalidate_recordset()
        self.assertEqual(
            {item.id: (item.sha256, item.content) for item in artifacts}, original
        )
        self.assertEqual(sample._get_signed_xml(), signed_xml)
        self.assertIn(sample.pdf_filename, sample.action_download_pdf()["url"])
        with self.assertRaises(AccessError):
            sample.write({"name": "Changed note sample"})
        with self.assertRaises(AccessError):
            sample.unlink()
        with self.assertRaisesRegex(UserError, "already been generated"):
            sample.action_generate_pdf()
        return text

    def test_credit_cancellation_a4(self):
        sample, note = self.create_note_sample()
        self._check_pdf(sample, note, "Nota de crédito electrónica")

    def test_partial_return_a4(self):
        sample, note = self.create_note_sample(
            operation="return", reason="Devolución parcial"
        )
        self._check_pdf(sample, note, "Nota de crédito electrónica")

    def test_debit_amount_increase_a4(self):
        sample, note = self.create_note_sample("56", "amount", "Aumento de monto")
        self._check_pdf(sample, note, "Nota de débito electrónica")

    def test_debit_cancellation_of_credit_a4(self):
        credit_sample, credit = self.create_note_sample()
        target = credit_sample.document_id
        for state, role in (
            ("submitted", "sii_response"),
            ("accepted", "status_response"),
        ):
            artifact = self.create_artifact(target, role, b"synthetic local acceptance")
            target.action_record_transition(
                state, "test_accepted_credit", artifact_id=artifact.id
            )
        sample, note = self.issue_note_sample(
            credit, target, "56", "cancel", "Anula nota de crédito"
        )
        self._check_pdf(sample, note, "Nota de débito electrónica")

        self.env["res.lang"].sudo()._activate_lang("es_CL")
        with patch.object(
            type(note),
            "_l10n_cl_get_withholdings",
            return_value=[{"tax_name": "Retención IVA", "tax_amount": 1900}],
        ):
            pdf_bytes, _ = (
                self.env["ir.actions.report"]
                .with_context(force_report_rendering=True)
                ._render_qweb_pdf("l10n_cl_dte_report.fiscal_invoice_pdf", note.ids)
            )
        pages = PdfReader(io.BytesIO(pdf_bytes)).pages
        self.assertEqual(len(pages), 1)
        self.assertIn("ORIGINAL", pages[0].extract_text())

    def test_tampered_note_is_rejected_even_with_valid_artifact_hash(self):
        sample, _note = self.create_note_sample()
        content = sample._get_signed_xml().replace(
            b"<FolioRef>730</FolioRef>", b"<FolioRef>731</FolioRef>"
        )
        self.assertNotEqual(content, sample._get_signed_xml())
        original_create = self.create_artifact

        def create_evidence(document, role, payload=b"synthetic evidence"):
            return original_create(
                document, role, content if role == "signed_xml" else payload
            )

        other = self.create_document(document_code="61")
        with patch.object(self, "create_artifact", side_effect=create_evidence):
            self.put_document_in_queued_state(other)
        other_sample = self.create_sample(other)
        other_sample.signed_artifact_id.action_verify_integrity()
        with self.assertRaisesRegex(ValidationError, "digest"):
            other_sample.action_generate_pdf()
        self.assertEqual(other_sample.state, "draft")
        self.assertFalse(other_sample.pdf_content)
