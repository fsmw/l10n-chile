# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import io
import re
from decimal import Decimal
from unittest.mock import patch

from pypdf import PdfReader

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import HttpCase, tagged

from .common import DteReportTestCase


@tagged("post_install", "-at_install")
class TestBoletaReceipt(DteReportTestCase, HttpCase):
    def _create_boleta_sample(self, code, line_count=1):
        # The class runs as the DTE manager, who cannot read modules.
        modules = self.env["ir.module.module"].sudo()
        if not modules.search_count(
            [("name", "=", "l10n_cl_dte_boleta"), ("state", "=", "installed")]
        ):
            self.skipTest("Boleta issuance is not installed")
        from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
            BoletaSnapshotService,
        )

        invoice = self.make_invoice(code=code, taxable=code == "39", post=False)
        line = invoice.invoice_line_ids[0]
        invoice.write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": line.product_id.id,
                            "account_id": line.account_id.id,
                            "name": f"Receipt line {number}",
                            "quantity": 1,
                            "price_unit": 100,
                            "tax_ids": [Command.set(line.tax_ids.ids)],
                        }
                    )
                    for number in range(2, line_count + 1)
                ]
            }
        )
        invoice.action_post()
        self.validate_authorization(document_code=code, folio_start=810, folio_end=813)
        self.create_signing_profile()
        with patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit_for",
            return_value=Decimal(999999999),
        ):
            document = invoice.with_user(self.dte_manager).issue_dte()
        return self.create_sample(document)

    def _check_real_boleta_reports(self, code):
        sample = self._create_boleta_sample(code).with_context(
            force_report_rendering=True
        )
        artifact = sample.signed_artifact_id
        original = base64.b64decode(artifact.content)
        values = self.env[
            "report.l10n_cl_dte_report.boleta_receipt"
        ]._get_report_values(sample.ids)["sample_data"][sample.id]
        self.assertEqual(values["issuer_name"], self.company.name)
        self.assertEqual(values["document_code"], code)
        self.assertTrue(values["exempt"] if code == "41" else values["vat"])
        sample.action_generate_pdf()
        a4 = PdfReader(io.BytesIO(base64.b64decode(sample.pdf_content)))
        self.assertEqual(len(a4.pages), 1)
        self.assertAlmostEqual(
            float(a4.pages[0].mediabox.width) * 25.4 / 72, 210, delta=1
        )
        a4_hash = sample.pdf_sha256
        action = sample.action_print_thermal()
        pdf, _kind = (
            self.env["ir.actions.report"]
            .with_context(force_report_rendering=True)
            ._render_qweb_pdf(action["report_name"], res_ids=sample.ids)
        )
        receipt = PdfReader(io.BytesIO(pdf))
        self.assertTrue(receipt.pages)
        self.assertAlmostEqual(
            float(receipt.pages[0].mediabox.width) * 25.4 / 72, 80, delta=1
        )
        text = " ".join(" ".join(page.extract_text().split()) for page in receipt.pages)
        self.assertIn("Total CLP", text)
        self.assertIn(values["total"], text)
        self.assertIn("exenta" if code == "41" else "electrónica", text)
        self.assertEqual(sample.pdf_sha256, a4_hash)
        self.assertEqual(base64.b64decode(artifact.content), original)

    def test_taxable_boleta_a4_and_thermal_pdf(self):
        self._check_real_boleta_reports("39")

    def test_exempt_boleta_a4_and_thermal_pdf(self):
        self._check_real_boleta_reports("41")

    def _thermal_receipt_html(self, sample):
        html, _kind = (
            self.env["ir.actions.report"]
            .with_context(force_report_rendering=True)
            ._render_qweb_html("l10n_cl_dte_report.boleta_receipt", sample.ids)
        )
        # Drop the inline PDF417 image so assertion messages stay readable.
        html = re.sub(r'src="data:[^"]*"', 'src=""', html.decode())
        return " ".join(html.split())

    def test_thermal_receipt_names_the_environment_in_spanish(self):
        sample = self._create_boleta_sample("39")
        document = sample.document_id
        self.assertEqual(document.sii_environment, "demo")
        html = self._thermal_receipt_html(sample)
        self.assertIn("Ambiente: Demostración (sin validez tributaria)", html)
        self.assertNotIn("Ambiente: demo", html)
        # Issuing in another environment needs a different CAF and signing
        # setup; the receipt only reads the stored value, so set it directly.
        for environment, label in (
            ("certification", "Ambiente: Certificación"),
            ("production", None),
        ):
            self.env.cr.execute(
                "UPDATE l10n_cl_electronic_document SET sii_environment = %s "
                "WHERE id = %s",
                (environment, document.id),
            )
            document.invalidate_recordset(["sii_environment"])
            html = self._thermal_receipt_html(sample)
            self.assertNotIn(f"Ambiente: {environment}", html)
            if label:
                self.assertIn(label, html)
            else:
                self.assertNotIn("Ambiente:", html)

    def test_valid_xml_for_another_folio_is_rejected(self):
        sample = self._create_boleta_sample("39")
        content = base64.b64decode(sample.signed_artifact_id.content)
        original_create = self.create_artifact

        def create_evidence(document, role, payload=b"synthetic evidence"):
            return original_create(
                document, role, content if role == "signed_xml" else payload
            )

        other = self.create_document(document_code="39")
        with patch.object(self, "create_artifact", side_effect=create_evidence):
            self.put_document_in_queued_state(other)
        other_sample = self.create_sample(other)
        with self.assertRaisesRegex(ValidationError, "identity does not match"):
            other_sample._get_signed_xml()

    def _thermal_receipt_text(self, sample):
        html, _kind = self.env["ir.actions.report"]._render_qweb_html(
            "l10n_cl_dte_report.boleta_receipt", sample.ids
        )
        return " ".join(html.decode().split())

    def test_thermal_receipt_prints_the_sii_resolution(self):
        self.company.sudo().write(
            {
                "dte_sii_resolution_number": "80",
                "dte_sii_resolution_date": "2014-08-22",
            }
        )
        sample = self._create_boleta_sample("39")
        text = self._thermal_receipt_text(sample)
        stamp = text.index("Timbre electrónico SII")
        resolution = text.index("Res. N° 80 de 2014")
        self.assertLess(stamp, resolution)
        self.assertLess(resolution, text.index("Verifique en www.sii.cl"))
        self.company.sudo().dte_sii_resolution_date = False
        self.assertNotIn("Res. N°", self._thermal_receipt_text(sample))
