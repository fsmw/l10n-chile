# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import json

from odoo import Command
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase
from odoo.tests import tagged

from . import test_incoming_validation as validation

CERTIFICATION_KEY_ID = "100"
HELPERS = validation.TestIncomingValidation.__dict__


@tagged("post_install", "-at_install")
class TestIncomingEnvironment(DteInvoiceTestCase):
    """A Production inbox refuses DTEs stamped with an SII Certification CAF."""

    _signed = HELPERS["_signed"]
    _envelope = HELPERS["_envelope"]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.receiver.sudo().vat = "76234567-6"
        cls.recipient = (
            cls.env["res.company"]
            .sudo()
            .create(
                {
                    "name": "Incoming synthetic recipient",
                    "partner_id": cls.receiver.id,
                    "currency_id": cls.env.ref("base.CLP").id,
                    "country_id": cls.chile.id,
                    "dte_sii_environment": "demo",
                }
            )
        )
        cls.dte_manager.sudo().write({"company_ids": [Command.link(cls.recipient.id)]})

    def setUp(self):
        super().setUp()
        self.signing_profile = self.create_signing_profile()
        self.imports = (
            self.env["l10n_cl.incoming.dte.import"]
            .with_company(self.recipient)
            .with_context(allowed_company_ids=[self.recipient.id])
        )

    def _import(self, environment, key_id=None):
        if key_id:
            # The issuer's CAF and its synthetic SII trust key use this IDK.
            self.sii_key_id = key_id
        self.recipient.sudo().dte_sii_environment = environment
        batch = self.imports._import_xml(self._signed())
        return batch, batch.line_ids.incoming_document_id

    def _assert_refused(self, diagnostics):
        diagnostics = json.loads(diagnostics)
        self.assertEqual([item["stage"] for item in diagnostics], ["environment"])
        self.assertIn("Certification", diagnostics[0]["message"])

    def test_production_inbox_refuses_a_certification_dte(self):
        batch, document = self._import("production", CERTIFICATION_KEY_ID)
        self.assertEqual(batch.environment, "production")
        self.assertEqual(batch.state, "invalid")
        self.assertFalse(document)
        self.assertEqual(batch.line_ids.result, "invalid")
        self.assertEqual(batch.line_ids.ted_state, "valid")
        self._assert_refused(batch.line_ids.diagnostics)

    def test_production_inbox_refuses_a_certification_dte_in_an_envelope(self):
        self.sii_key_id = CERTIFICATION_KEY_ID
        self.recipient.sudo().dte_sii_environment = "production"
        batch = self.imports._import_xml(self._envelope(self._signed()))
        self.assertEqual(batch.state, "invalid")
        self.assertFalse(batch.line_ids.incoming_document_id)
        self._assert_refused(batch.line_ids.diagnostics)

    def test_direct_import_marks_a_certification_dte_invalid(self):
        self.sii_key_id = CERTIFICATION_KEY_ID
        self.recipient.sudo().dte_sii_environment = "production"
        document = (
            self.env["l10n_cl.incoming.dte"]
            .with_company(self.recipient)
            .with_context(allowed_company_ids=[self.recipient.id])
            ._import_xml(self._signed())
        )
        self.assertEqual(document.sii_environment, "production")
        self.assertEqual(document.xml_validation_state, "invalid")
        self._assert_refused(document.diagnostics)

    def test_production_inbox_accepts_a_production_dte(self):
        batch, document = self._import("production")
        self.assertEqual(batch.state, "imported", batch.diagnostics)
        self.assertEqual(
            document.xml_validation_state, "validated", document.diagnostics
        )

    def test_certification_inbox_accepts_a_certification_dte(self):
        batch, document = self._import("certification", CERTIFICATION_KEY_ID)
        self.assertEqual(batch.state, "imported", batch.diagnostics)
        self.assertEqual(
            document.xml_validation_state, "validated", document.diagnostics
        )

    def test_revalidation_keeps_the_environment_of_the_record(self):
        _batch, document = self._import("certification", CERTIFICATION_KEY_ID)
        self.recipient.sudo().dte_sii_environment = "production"
        document.action_validate()
        self.assertEqual(document.sii_environment, "certification")
        self.assertEqual(
            document.xml_validation_state, "validated", document.diagnostics
        )
