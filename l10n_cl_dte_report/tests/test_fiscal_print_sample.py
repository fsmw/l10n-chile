# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Certification print samples use the fiscal print of the DTE.

The SII Manual de Muestras Impresas reviews the print the company will use:
the box with RUT, type and folio, the SII stamp with its resolution and, for
invoices, a cedible copy with the acuse de recibo. Notes have no cedible copy.
"""

import base64
from io import BytesIO
from unittest.mock import patch

from pypdf import PdfReader

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import NoteSampleCase

FISCAL_REPORT = "l10n_cl_dte_report.fiscal_invoice_pdf"
STAMP_TEXTS = ("S.I.I.", "Res.", "Verifique documento: www.sii.cl")
RECEIPT_TEXTS = ("Nombre", "Recinto", "Firma", "Ley 19.983")


def _pages_text(pdf_bytes):
    return [
        " ".join(page.extract_text().split())
        for page in PdfReader(BytesIO(pdf_bytes)).pages
    ]


@tagged("post_install", "-at_install")
class TestFiscalPrintSample(NoteSampleCase):
    def _generate(self, sample):
        sample.with_context(force_report_rendering=True).action_generate_pdf()
        return _pages_text(base64.b64decode(sample.pdf_content))

    def _create_package(self, samples):
        return (
            self.env["l10n_cl.dte.report.sample.package"]
            .with_user(self.dte_manager)
            .create(
                {
                    "name": "Synthetic certification samples",
                    "company_id": self.company.id,
                    "sample_ids": [(6, 0, samples.ids)],
                }
            )
        )

    def test_invoice_sample_has_an_original_and_a_cedible_copy(self):
        document = self.create_signed_document(folio_start=960)

        pages = self._generate(self.create_sample(document))

        self.assertEqual(len(pages), 2)
        for text in pages:
            self.assertIn("FACTURA ELECTRÓNICA", text)
            for expected in STAMP_TEXTS:
                self.assertIn(expected, text)
        self.assertIn("ORIGINAL", pages[0])
        self.assertNotIn("Recinto", pages[0])
        self.assertIn("CEDIBLE", pages[1])
        for expected in RECEIPT_TEXTS:
            self.assertIn(expected, pages[1])

    def test_credit_note_sample_has_one_copy_without_cedible(self):
        sample, note = self.create_note_sample()
        target = note.dte_note_target_document_id
        target_type = (
            self.env["l10n_latam.document.type"]
            .with_context(lang="es_CL")
            .search(
                [("code", "=", target.document_code), ("country_id.code", "=", "CL")],
                limit=1,
            )
        )

        pages = self._generate(sample)

        self.assertEqual(len(pages), 1)
        self.assertIn("NOTA DE CRÉDITO ELECTRÓNICA", pages[0])
        # SII minimum reference: document name in words, folio, date, reason.
        for expected in (
            "Documento de referencia",
            target_type.name,
            str(target.folio),
            note.dte_note_target_move_id.invoice_date.strftime("%d/%m/%Y"),
            note.dte_note_reason,
        ):
            self.assertIn(expected, pages[0])
        for expected in STAMP_TEXTS:
            self.assertIn(expected, pages[0])
        self.assertNotIn("CEDIBLE", pages[0])
        self.assertNotIn("Recinto", pages[0])

    def test_sample_renders_the_fiscal_print_of_its_invoice(self):
        document = self.create_signed_document(folio_start=964)
        sample = self.create_sample(document)

        with self.mock_pdf_renderer(pages=2) as renderer:
            sample.action_generate_pdf()

        renderer.assert_called_once_with(FISCAL_REPORT, document.source_move_id.ids)
        self.assertEqual(sample.state, "generated")

    def test_sample_without_its_fiscal_print_is_refused(self):
        document = self.create_signed_document(folio_start=968)
        sample = self.create_sample(document)
        move_class = type(document.source_move_id)
        no_document = self.env["l10n_cl.electronic.document"]

        with (
            patch.object(
                move_class,
                "_get_signed_dte_print_document",
                return_value=no_document,
            ),
            self.mock_pdf_renderer(pages=2) as renderer,
            self.assertRaises(UserError),
        ):
            sample.action_generate_pdf()

        renderer.assert_not_called()
        self.assertEqual(sample.state, "draft")

    def test_each_copy_must_fit_on_one_page(self):
        document = self.create_signed_document(folio_start=972)
        sample = self.create_sample(document)

        with self.mock_pdf_renderer(pages=3), self.assertRaises(ValidationError):
            sample.action_generate_pdf()

        self.assertEqual(sample.state, "draft")

    def test_package_joins_the_generated_sample_pdfs(self):
        invoice_sample = self.create_sample(
            self.create_signed_document(folio_start=976)
        )
        source, target, _snapshot = self.create_accepted_source()
        note_sample, _note = self.issue_note_sample(
            source, target, "61", "cancel", "Anulación documentada"
        )
        invoice_pages = self._generate(invoice_sample)
        note_pages = self._generate(note_sample)
        package = self._create_package(invoice_sample | note_sample)

        with patch.object(
            type(self.env["ir.actions.report"]),
            "_render_qweb_pdf",
            side_effect=AssertionError("The package must not render again."),
        ):
            package.action_generate_package()

        package_pages = _pages_text(base64.b64decode(package.pdf_content))
        self.assertEqual(package_pages, invoice_pages + note_pages)
        self.assertEqual(
            [item["pages"] for item in package.manifest["samples"]], [2, 1]
        )
