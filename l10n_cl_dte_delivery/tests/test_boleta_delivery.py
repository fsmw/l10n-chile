# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from decimal import Decimal
from unittest.mock import patch

from lxml import etree

from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_gateway.services.boleta_rest import SiiBoletaRestClient
from odoo.addons.l10n_cl_dte_gateway.tests.common_certification_request import (
    configure_company_certification,
    create_sii_caf,
)
from odoo.addons.l10n_cl_dte_gateway.tests.test_production_readiness import (
    TestDteProductionReadiness,
)
from odoo.addons.l10n_cl_dte_report.tests.common import DteReportTestCase

SII = "http://www.sii.cl/SiiDte"
NS = {"s": SII}


@tagged("post_install", "-at_install")
class TestBoletaDelivery(DteReportTestCase):
    """Boletas reach the customer as the signed DTE, never inside an EnvioDTE."""

    def setUp(self):
        super().setUp()
        modules = self.env["ir.module.module"].sudo()
        if not modules.search_count(
            [("name", "=", "l10n_cl_dte_boleta"), ("state", "=", "installed")]
        ):
            self.skipTest("Boleta issuance is not installed")
        self.receiver.sudo().l10n_cl_dte_email = "dte@receiver.example"

    def _issue_boleta(self, code):
        from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
            BoletaSnapshotService,
        )

        invoice = self.make_invoice(code, taxable=code == "39")
        with patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit",
            return_value=Decimal("999999999"),
        ):
            document = invoice.with_user(self.dte_manager).issue_dte()
        submission = (
            self.env["l10n_cl.electronic.submission"]
            .sudo()
            .search([("document_id", "=", document.id)])
            .with_context(queue_job__no_delay=True)
        )
        return document, submission

    def _accept(self, submission):
        upload = {
            "state": "submitted",
            "track_id": "4567",
            "transport_code": "REC",
            "raw_response": b'{"trackid": 4567}',
        }
        status = {
            "state": "accepted",
            "track_id": "4567",
            "transport_code": "EPR",
            "raw_response": b'{"estado": "EPR"}',
            "error_summary": "",
        }
        with (
            patch.object(SiiBoletaRestClient, "send_envelope", return_value=upload),
            patch.object(SiiBoletaRestClient, "query", return_value=status),
            self.mock_pdf_renderer(),
        ):
            submission._job_send_to_sii()
            submission._job_query_sii_status()
        self.assertEqual(submission.state, "accepted")

    def _delivered_xml(self, move):
        mail = (
            self.env["mail.mail"]
            .sudo()
            .search([("model", "=", "account.move"), ("res_id", "=", move.id)])
        )
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail.email_to, "dte@receiver.example")
        return mail.attachment_ids.filtered(lambda item: item.name.endswith(".xml"))

    def _assert_signed_boleta(self, attachment, document):
        signed = base64.b64decode(
            document._get_signed_artifact().with_context(bin_size=False).content
        )
        self.assertEqual(attachment.raw, signed)
        root = etree.fromstring(attachment.raw)
        self.assertEqual(etree.QName(root).localname, "DTE")
        self.assertEqual(
            root.findtext("s:Documento/s:Encabezado/s:IdDoc/s:TipoDTE", namespaces=NS),
            document.document_code,
        )

    def test_production_boleta_is_emailed_after_acceptance(self):
        TestDteProductionReadiness.configure_company_production(self)
        self.company.sudo().dte_sii_environment = "production"
        TestDteProductionReadiness.create_production_caf(
            self, code="39", folio_start=700
        )
        document, submission = self._issue_boleta("39")
        self.assertEqual(document.sii_environment, "production")
        move = document.source_move_id
        self._accept(submission)
        self.assertEqual(move.dte_delivery_state, "sent", move.dte_delivery_message)
        self._assert_signed_boleta(self._delivered_xml(move), document)

    def test_certification_exempt_boleta_can_be_sent_manually(self):
        configure_company_certification(self)
        create_sii_caf(self, "certification", code="41", folio_start=720)
        document, submission = self._issue_boleta("41")
        self.assertEqual(document.sii_environment, "certification")
        move = document.source_move_id
        self._accept(submission)
        with self.mock_pdf_renderer():
            move.with_user(self.dte_manager).action_send_dte_to_customer()
        self.assertEqual(move.dte_delivery_state, "sent")
        self._assert_signed_boleta(self._delivered_xml(move), document)

    def test_certification_invoice_travels_in_an_envelope_to_the_customer(self):
        configure_company_certification(self)
        create_sii_caf(self, "certification", code="33", folio_start=730)
        invoice = self.make_invoice("33")
        document = invoice.with_user(self.dte_manager).issue_dte()
        root = etree.fromstring(invoice._dte_delivery_xml(document))
        self.assertEqual(etree.QName(root).localname, "EnvioDTE")
        self.assertEqual(
            root.findtext("s:SetDTE/s:Caratula/s:RutReceptor", namespaces=NS),
            self.receiver.vat,
        )
        self.assertEqual(
            root.findtext("s:SetDTE/s:Caratula/s:NroResol", namespaces=NS), "0"
        )
        self.assertEqual(
            root.findtext(".//s:IdDoc/s:TipoDTE", namespaces=NS),
            "33",
        )
