# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_gateway.tests.common_certification_request import (
    FakeSiiSession,
    configure_company_certification,
    create_sii_caf,
    dte_status_response,
    fake_sii,
)
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase


@tagged("post_install", "-at_install")
class TestCertificationIssuance(DteInvoiceTestCase):
    """Accounting issues 33/34 to SII Certification like it does to Production."""

    def setUp(self):
        super().setUp()
        configure_company_certification(self)

    def _issue(self, code, folio):
        create_sii_caf(self, "certification", code=code, folio_start=folio)
        invoice = self.make_invoice(code=code, taxable=code == "33")
        move = self.env["account.move"].with_user(self.dte_manager).browse(invoice.id)
        document = move.issue_dte()
        submission = (
            self.env["l10n_cl.electronic.submission"]
            .sudo()
            .search([("document_id", "=", document.id)])
        )
        return move, document, submission

    def _check_issue_send_and_query(self, code, folio):
        move, document, submission = self._issue(code, folio)
        self.assertEqual(document.sii_environment, "certification")
        self.assertEqual(submission.environment, "certification")
        session = FakeSiiSession(statuses=[dte_status_response(code)])
        with fake_sii(session):
            submission._job_send_to_sii()
            envelope = submission.transport_request_artifact_id
            self.assertEqual(submission.state, "submitted", submission.sii_message)
            # Repeating the Accounting action keeps the DTE, folio and envelope.
            self.assertEqual(move.issue_dte(), document)
            submission.with_context(
                queue_job__no_delay=True
            ).action_enqueue_status_query()
        self.assertEqual(session.upload_count(), 1)
        self.assertEqual(submission.transport_request_artifact_id, envelope)
        self.assertEqual(document.folio, folio)
        self.assertEqual(len(move.dte_document_ids), 1)
        self.assertEqual(submission.state, "accepted", submission.sii_message)
        self.assertEqual(document.fiscal_state, "accepted")

    def test_invoice_33_issued_sent_and_queried_in_certification(self):
        self._check_issue_send_and_query("33", 800)

    def test_invoice_34_issued_sent_and_queried_in_certification(self):
        self._check_issue_send_and_query("34", 900)

    def test_cover_rejection_is_terminal(self):
        _, document, submission = self._issue("33", 950)
        session = FakeSiiSession(
            statuses=[dte_status_response("33", accepted=0, state="RCT")]
        )
        with fake_sii(session):
            submission._job_send_to_sii()
            submission._job_query_sii_status()
        self.assertEqual(submission.state, "rejected")
        self.assertEqual(document.fiscal_state, "rejected")
        self.assertIn("RCT", submission.sii_message)

    def _production_caf(self):
        """Switch to Production with a new CAF for folios 800-802."""
        self.create_signing_profile(company=self.company, environment="production")
        self.company.sudo().dte_sii_environment = "production"
        # The production CAF is another file for the same folio range.
        signed_on = fields.Date.today() - timedelta(days=1)
        vat = self.company.partner_id.vat
        authorization = (
            self.env["l10n_cl.caf.authorization"]
            .with_user(self.dte_manager)
            .create(
                {
                    "name": "Synthetic production CAF 33",
                    "company_id": self.company.id,
                    "sii_environment": "production",
                    "document_code": "33",
                    "issuer_vat": vat,
                    "folio_start": 800,
                    "folio_end": 802,
                    "date_from": signed_on,
                    "caf_file": base64.b64encode(
                        self.build_caf_xml(
                            folio_start=800,
                            folio_end=802,
                            issuer_vat=vat,
                            date_from=signed_on,
                        )
                    ),
                }
            )
        )
        authorization.action_validate_authorization()
        return authorization

    def test_production_reuses_certification_folios_in_another_journal(self):
        cert_move, cert_document, _submission = self._issue("33", 800)
        self._production_caf()
        invoice = self.make_invoice(code="33", post=False)
        journal = invoice.journal_id.sudo().copy(
            {"name": "Ventas produccion", "code": "VPRD"}
        )
        invoice.write(
            {
                "journal_id": journal.id,
                "l10n_latam_document_type_id": self.document_types["33"].id,
            }
        )
        invoice.action_post()
        move = self.env["account.move"].with_user(self.dte_manager).browse(invoice.id)

        document = move.issue_dte()

        self.assertEqual(document.sii_environment, "production")
        self.assertEqual(document.folio, 800)
        self.assertEqual(cert_document.folio, 800)
        self.assertEqual(
            move.l10n_latam_document_number, cert_move.l10n_latam_document_number
        )

    def test_production_folio_taken_in_the_same_journal_is_refused_clearly(self):
        cert_move, _document, _submission = self._issue("33", 800)
        authorization = self._production_caf()
        invoice = self.make_invoice(code="33")
        move = self.env["account.move"].with_user(self.dte_manager).browse(invoice.id)
        self.assertEqual(move.journal_id, cert_move.journal_id)

        with self.assertRaisesRegex(UserError, "another journal"):
            with self.env.cr.savepoint():
                move.issue_dte()

        self.assertFalse(move.dte_document_ids)
        self.assertFalse(
            self.env["l10n_cl.caf.folio"]
            .sudo()
            .search([("authorization_id", "=", authorization.id)])
        )
