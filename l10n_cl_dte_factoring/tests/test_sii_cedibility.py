# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_gateway.services.certification_auth import (
    SiiTransportError,
)

from .common import FactoringTestCase, cedibility


@tagged("post_install", "-at_install")
class TestSiiCedibility(FactoringTestCase):
    """The AEC is signed only for a DTE the SII registry lets be assigned."""

    def assert_refused(self, answer, message):
        self.cedibility.return_value = answer
        assignment = self.new_assignment()
        with self.assertRaisesRegex(UserError, message):
            assignment.action_build_aec()
        self.assertEqual(assignment.state, "draft")
        self.assertFalse(assignment.aec_evidence_id)

    def test_the_registry_is_asked_for_the_issued_dte(self):
        assignment = self.signed_assignment()

        self.assertEqual(assignment.state, "signed")
        self.cedibility.assert_called_once()
        _company, issuer, code, folio = self.cedibility.call_args.args
        self.assertEqual(issuer, self.company.partner_id.vat)
        self.assertEqual((code, folio), ("33", 100))

    def test_claimed_or_annulled_dte_is_not_signed(self):
        for code, description in (
            (24, "DTE No Cedible, DTE reclamado por el receptor"),
            (21, "DTE No cedible, referenciado por nota de credito de anulacion"),
            (20, "Tipo de documento no es cedible"),
        ):
            with self.subTest(code=code):
                self.assert_refused(
                    cedibility(code, description), f"{code}: {description}"
                )

    def test_unconfirmed_answers_are_not_signed(self):
        for code, description in (
            (18, "Documento no ha sido recibido"),
            (-1, "Error interno"),
            (3, "Tipo de documento no corresponde"),
        ):
            with self.subTest(code=code):
                self.assert_refused(
                    cedibility(code, description), f"{code}: {description}"
                )

    def test_cedible_answers_are_signed(self):
        """22 has no receipt event yet: the sworn declaration covers it."""
        for code in (22, 23, 25):
            with self.subTest(code=code):
                self.cedibility.return_value = cedibility(code, "Synthetic")
                assignment = self.new_assignment()
                assignment.action_build_aec()
                self.assertEqual(assignment.state, "signed")
                assignment.action_cancel()

    def test_registry_failure_keeps_the_draft(self):
        self.cedibility.side_effect = SiiTransportError(
            "synthetic connection reset", dispatched=True
        )
        assignment = self.new_assignment()
        with self.assertRaisesRegex(UserError, "synthetic connection reset"):
            assignment.action_build_aec()
        self.assertEqual(assignment.state, "draft")
