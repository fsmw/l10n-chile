# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import io
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pypdf import PdfWriter

from odoo import Command
from odoo.tests import HttpCase

from odoo.addons.base.models.ir_actions_report import IrActionsReport
from odoo.addons.l10n_cl_dte_note.tests.common import DteNoteTestCase
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase

# An invoice sample prints the original and the cedible copy.
INVOICE_SAMPLE_PAGES = 2


def use_compact_caf_key(test_class):
    """Give a CAF test class a key whose TED fits in one PDF417 symbol.

    This key is test-only and is never used for SII or production data.
    """
    test_class.caf_test_key = rsa.generate_private_key(
        public_exponent=65537, key_size=512
    )
    test_class.caf_private_pem = test_class.caf_test_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode("ascii")
    test_class.caf_public_pem = (
        test_class.caf_test_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )
    test_class.caf_public_numbers = (
        test_class.caf_test_key.public_key().public_numbers()
    )


class DteReportTestCase(DteInvoiceTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        use_compact_caf_key(cls)

    def mock_pdf_renderer(self, pages=1):
        writer = PdfWriter()
        for _page in range(pages):
            writer.add_blank_page(width=595, height=842)
        output = io.BytesIO()
        writer.write(output)
        return patch.object(
            IrActionsReport,
            "_render_qweb_pdf",
            return_value=(output.getvalue(), "pdf"),
        )

    def create_signed_document(self, code="33", folio_start=710):
        invoice = self.make_invoice(code=code)
        self.validate_authorization(
            document_code=code,
            folio_start=folio_start,
            folio_end=folio_start + 3,
        )
        self.create_signing_profile()
        return invoice.with_user(self.dte_manager).issue_dte()

    def create_sample(self, document):
        return (
            self.env["l10n_cl.dte.report.sample"]
            .with_user(self.dte_manager)
            .create({"document_id": document.id})
        )


class NoteSampleCase(DteReportTestCase, DteNoteTestCase, HttpCase):
    """Base for print samples of invoices and notes rendered to real PDF."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The native debit wizard recomputes LATAM types from fiscal country
        # and journal policy, not the manually selected type in generic fixtures.
        cls.company.sudo().account_fiscal_country_id = cls.chile
        taxes = cls.tax_19 | cls.tax_sale_a | cls.tax_purchase_a
        taxes.tax_group_id.sudo().country_id = cls.chile
        taxes.sudo().country_id = cls.chile
        cls.company.partner_id.sudo().l10n_cl_sii_taxpayer_type = "1"
        cls.receiver.l10n_cl_sii_taxpayer_type = "1"
        cls.company_data["default_journal_sale"].l10n_latam_use_documents = True
        cls.prepare_fiscal_print()

    @classmethod
    def prepare_fiscal_print(cls):
        """Activate es_CL and the withholding groups the fiscal print reads.

        The generic accounting fixture has no Chilean chart of accounts.
        """
        cls.env["res.lang"].sudo()._activate_lang("es_CL")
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

    def issue_note_sample(self, source, target, code, operation, reason):
        """Issue a credit (61) or debit (56) note and create its sample."""
        if code == "61":
            note = self.create_credit_note(source, target, operation=operation)
            note.dte_note_reason = reason
            line = note.invoice_line_ids.filtered(
                lambda item: item.display_type == "product"
            )[:1]
            if operation == "return":
                line.quantity /= 2
        else:
            wizard = self.env["account.debit.note"].create(
                {
                    "move_ids": [Command.set(source.ids)],
                    "date": source.invoice_date,
                    "reason": reason,
                    "dte_note_operation": operation,
                }
            )
            action = wizard.create_debit()
            note = self.env["account.move"].browse(action["res_id"])
            if operation == "amount":
                source_line = source.invoice_line_ids.filtered(
                    lambda item: item.display_type == "product"
                )[:1]
                note.invoice_line_ids = [
                    Command.create(
                        {
                            "product_id": source_line.product_id.id,
                            "account_id": source_line.account_id.id,
                            "name": "Synthetic debit adjustment",
                            "quantity": 1,
                            "price_unit": 100,
                            "dte_note_origin_line_number": 1,
                            "tax_ids": [Command.set(source_line.tax_ids.ids)],
                        }
                    )
                ]
        self.validate_authorization(document_code=code, folio_start=920, folio_end=923)
        note.action_post()
        document = note.with_user(self.dte_manager).issue_dte()
        return self.create_sample(document), note

    def create_note_sample(self, code="61", operation="cancel", reason=None):
        source, target, _snapshot = self.create_accepted_source()
        self.create_signing_profile()
        return self.issue_note_sample(
            source, target, code, operation, reason or "Anulación documentada"
        )
