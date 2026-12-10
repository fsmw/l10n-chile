# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase


@tagged("post_install", "-at_install")
class TestRejectedReissue(DteInvoiceTestCase):
    """A DTE that SII rejected never existed: the invoice issues a new one."""

    def setUp(self):
        super().setUp()
        self.validate_authorization(document_code="33", folio_start=620, folio_end=629)
        self.create_signing_profile()

    def _process(self, document, scenario):
        submission = (
            self.env["l10n_cl.electronic.submission"]
            .with_user(self.dte_manager)
            .search([("document_id", "=", document.id)])
        )
        submission.demo_scenario = scenario
        submission._job_send_to_sii()
        if submission.track_id:
            submission._job_query_sii_status()
        return document

    def _issue(self, invoice, scenario):
        document = invoice.with_user(self.dte_manager).issue_dte()
        return self._process(document, scenario)

    def test_rejected_invoice_is_corrected_and_issued_with_a_new_folio(self):
        invoice = self.make_invoice()
        rejected = self._issue(invoice, "rejected")
        self.assertEqual(rejected.fiscal_state, "rejected")
        self.assertTrue(invoice.dte_issuance_available)
        invoice.button_draft()
        invoice.invoice_line_ids[:1].price_unit += 10
        invoice.action_post()
        document = self._issue(invoice, "accepted")
        self.assertNotEqual(document, rejected)
        self.assertEqual(document.fiscal_state, "accepted")
        self.assertEqual(document.folio, rejected.folio + 1)
        self.assertEqual(
            document.source_key, f"{rejected.source_key}:reissue-{rejected.id}"
        )
        self.assertEqual(invoice.l10n_latam_document_number.lstrip("0"), "621")
        # The rejected evidence stays linked and unchanged.
        self.assertEqual(rejected.fiscal_state, "rejected")
        self.assertEqual(rejected.folio, 620)
        self.assertEqual(rejected.source_move_id, invoice)
        self.assertEqual(invoice.dte_document_ids, document)
        self.assertEqual(invoice.dte_document_count, 2)
        action = invoice.action_view_dte_documents()
        self.assertEqual(
            self.env["l10n_cl.electronic.document"].search(action["domain"]),
            rejected | document,
        )
        self.assertFalse(invoice.dte_issuance_available)

    def test_reissue_without_reset_and_after_a_second_rejection(self):
        invoice = self.make_invoice()
        first = self._issue(invoice, "rejected")
        second = self._issue(invoice, "rejected")
        self.assertEqual(second.folio, 621)
        self.assertEqual(second.source_key, f"{first.source_key}:reissue-{first.id}")
        third = self._issue(invoice, "accepted")
        self.assertEqual(third.folio, 622)
        self.assertEqual(third.source_key, f"{first.source_key}:reissue-{second.id}")
        self.assertEqual(invoice.dte_document_ids, third)
        self.assertEqual(invoice.dte_document_count, 3)

    def test_only_a_rejected_dte_is_issued_again(self):
        for scenario in (
            "accepted",
            "processing_then_accepted",
            "unknown_then_reconciled",
        ):
            with self.subTest(scenario=scenario):
                invoice = self.make_invoice()
                document = self._issue(invoice, scenario)
                self.assertNotEqual(document.fiscal_state, "rejected")
                self.assertEqual(
                    invoice.with_user(self.dte_manager).issue_dte(), document
                )
                self.assertEqual(invoice.dte_document_count, 1)

    def test_issuance_service_resumes_a_rejected_dte_without_opt_in(self):
        """Automatic issuers (POS) keep the rejected document for review."""
        invoice = self.make_invoice()
        rejected = self._issue(invoice, "rejected")
        adapter = invoice._get_dte_issuance_adapter("33")
        document = DteIssuanceService().issue(
            invoice.with_user(self.dte_manager), adapter, "33"
        )
        self.assertEqual(document, rejected)
        self.assertEqual(invoice.dte_document_count, 1)
