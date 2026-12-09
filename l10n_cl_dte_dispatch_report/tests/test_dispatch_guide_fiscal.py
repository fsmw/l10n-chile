# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import re
from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_dispatch.tests.common import DispatchRecordMixin
from odoo.addons.l10n_cl_dte_report.tests.common import DteReportTestCase

RECEIPT_TEXT = "letra c) del Art. 5° de la Ley 19.983"


@tagged("post_install", "-at_install")
class TestDispatchGuideFiscal(DispatchRecordMixin, DteReportTestCase):
    """SII Manual de Muestras Impresas and Res. Ex. 14/2005 for DTE 52."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dispatch_values = cls.build_dispatch_values(cls.receiver)

    def _signed_dispatch(self, **overrides):
        self.create_signing_profile()
        self.validate_authorization(document_code="52", folio_start=1, folio_end=10)
        dispatch = self._create_dispatch(**overrides)
        self._create_line(dispatch)
        dispatch.action_review()
        dispatch.action_freeze_snapshot()
        return dispatch.action_prepare_document().source_dispatch_id

    def _render(self, dispatch):
        action = self.env.ref("l10n_cl_dte_dispatch_report.action_dispatch_guide")
        html, _content_type = (
            self.env["ir.actions.report"]
            .with_user(self.dte_user)
            ._render_qweb_html(action.id, dispatch.ids)
        )
        return html.decode()

    def test_sale_guide_prints_a_cedible_copy_with_its_receipt_box(self):
        """IndTraslado 1: the third copy is «CEDIBLE CON SU FACTURA»."""
        # Arrange
        dispatch = self._signed_dispatch(transfer_indicator="1")
        # Act
        html = self._render(dispatch)
        # Assert
        self.assertEqual(html.count('data-copy="original"'), 1)
        self.assertEqual(html.count('data-copy="cedible"'), 1)
        self.assertIn("CEDIBLE CON SU FACTURA", html)
        self.assertEqual(html.count(RECEIPT_TEXT), 1)
        for field in ("Nombre:", "RUT:", "Fecha:", "Recinto:", "Firma:"):
            self.assertIn(field, html)

    def test_guide_prints_the_sii_layout_in_spanish(self):
        # Arrange
        dispatch = self._signed_dispatch(transfer_indicator="1")
        document = dispatch.document_ids
        # Act
        html = self._render(dispatch)
        # Assert
        self.assertIn("GUÍA DE DESPACHO ELECTRÓNICA", html)
        self.assertIn(f"N° <span>{document.folio}</span>", html)
        self.assertIn("1: Operación constituye venta", html)
        self.assertIn("Timbre Electrónico S.I.I.", html)
        self.assertRegex(
            html,
            r"Res\.\s*<span>0</span>\s*de\s*<span>[^<]*</span>\.\s*"
            r"Verifique documento: www\.sii\.cl",
        )
        self.assertIn("TOTAL", html)
        for english in ("Transfer indicator", "Carrier RUT", "Net:", "Quantity"):
            self.assertNotIn(english, html)

    def test_internal_transfer_prints_no_cedible_copy(self):
        """A transfer that is not a sale must not include the cedible copy."""
        # Arrange
        dispatch = self._signed_dispatch(transfer_indicator="5")
        # Act
        html = self._render(dispatch)
        # Assert
        self.assertEqual(html.count('data-copy="original"'), 1)
        self.assertNotIn('data-copy="cedible"', html)
        self.assertNotIn(RECEIPT_TEXT, html)
        self.assertIn("5: Traslados internos", html)

    def test_copy_label_defaults_to_the_copy_name(self):
        """Invoices pass no copy labels, so their cedible copy reads «CEDIBLE»."""
        # Arrange
        dispatch = self._signed_dispatch(transfer_indicator="1")
        model = type(self.env["l10n_cl.dte.dispatch"])
        original = model._get_dte_fiscal_report_data

        def without_labels(record):
            data = original(record)
            data.pop("copy_labels")
            return data

        # Act
        with patch.object(model, "_get_dte_fiscal_report_data", without_labels):
            html = self._render(dispatch)
        # Assert
        labels = re.findall(r'class="dte-fiscal-copy-label">([^<]*)<', html)
        self.assertEqual(labels, ["ORIGINAL", "CEDIBLE"])
