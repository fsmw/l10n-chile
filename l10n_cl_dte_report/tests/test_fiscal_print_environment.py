# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import io
from unittest.mock import patch

from pypdf import PdfReader

from odoo.tests import HttpCase, tagged

from .common import DteReportTestCase

DEMO_NOTICE = "Ambiente: Demostración (sin validez tributaria)"


@tagged("post_install", "-at_install")
class TestFiscalPrintEnvironment(DteReportTestCase, HttpCase):
    """A demo DTE must not print as a valid tax document."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"].sudo()._activate_lang("es_CL")
        # The generic accounting fixture has no Chilean withholding groups.
        for name in ("tax_group_ila", "tax_group_retenciones"):
            if (
                cls.env["account.chart.template"]
                .with_company(cls.company)
                .ref(name, raise_if_not_found=False)
            ):
                continue
            group = (
                cls.env["account.tax.group"]
                .sudo()
                .create({"name": name, "company_id": cls.company.id})
            )
            cls.env["ir.model.data"].sudo().create(
                {
                    "module": "account",
                    "name": f"{cls.company.id}_{name}",
                    "model": group._name,
                    "res_id": group.id,
                }
            )

    def _set_environment(self, document, environment):
        # Issuing in another environment needs a different CAF and signing
        # setup; the print only reads the stored value, so set it directly.
        self.env.cr.execute(
            "UPDATE l10n_cl_electronic_document SET sii_environment = %s "
            "WHERE id = %s",
            (environment, document.id),
        )
        document.invalidate_recordset(["sii_environment"])

    def _fiscal_pages(self, invoice):
        self.assertTrue(invoice.dte_fiscal_print_ready)
        pdf = invoice.with_context(
            force_report_rendering=True
        )._get_fiscal_dte_pdf_data()["content"]
        return [
            " ".join(page.extract_text().split())
            for page in PdfReader(io.BytesIO(pdf)).pages
        ]

    def test_demo_invoice_marks_every_copy_as_without_tax_validity(self):
        document = self.create_signed_document(folio_start=750)
        self.assertEqual(document.sii_environment, "demo")
        pages = self._fiscal_pages(document.source_move_id)
        self.assertEqual(len(pages), 2)
        for page, copy in zip(pages, ("ORIGINAL", "CEDIBLE"), strict=True):
            self.assertIn(copy, page)
            self.assertIn(DEMO_NOTICE, page)

    def test_certification_and_production_prints_have_no_notice(self):
        document = self.create_signed_document(folio_start=760)
        for environment in ("certification", "production"):
            self._set_environment(document, environment)
            for page in self._fiscal_pages(document.source_move_id):
                self.assertNotIn("Ambiente:", page)
                self.assertNotIn("Demostración", page)

    def test_builder_without_the_demo_key_still_renders(self):
        # Other DTE prints build their own data for this template.
        document = self.create_signed_document(folio_start=770)
        invoice = document.source_move_id
        move_class = type(invoice)
        build = move_class._get_dte_fiscal_report_data

        def without_demo(move):
            data = build(move)
            data.pop("demo")
            return data

        with patch.object(move_class, "_get_dte_fiscal_report_data", without_demo):
            html, _kind = self.env["ir.actions.report"]._render_qweb_html(
                "l10n_cl_dte_report.fiscal_invoice_pdf", invoice.ids
            )
        html = html.decode()
        self.assertEqual(html.count('name="dte_stamp"'), 2)
        self.assertNotIn('name="dte_environment"', html)
