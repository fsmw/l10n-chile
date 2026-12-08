# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)

from .common import PosBoletaCashierCase

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@tagged("post_install", "-at_install")
class TestPosReceiptStamp(PosBoletaCashierCase):
    """The POS receipt receives the folio and SII stamp of the issued boleta."""

    def _check_stamp(self, row):
        self.assertEqual(row["dte_receipt_document_code"], "39")
        self.assertEqual(row["dte_receipt_folio"], 840)
        self.assertEqual(
            base64.b64decode(row["dte_receipt_barcode"])[:8], PNG_SIGNATURE
        )
        self.assertEqual(row["dte_receipt_resolution_number"], "80")
        self.assertEqual(row["dte_receipt_resolution_year"], "2014")
        self.assertEqual(row["dte_receipt_environment"], "demo")

    def test_summary_sale_returns_the_stamp_to_the_receipt(self):
        self._check_stamp(self._sync_as_cashier("session_summary"))

    def test_invoiced_sale_returns_the_stamp_to_the_receipt(self):
        self._check_stamp(self._sync_as_cashier("per_order_invoice"))

    def test_sale_without_dte_has_no_stamp(self):
        row = self._sync_as_cashier(
            "session_summary",
            patch.object(DteIssuanceService, "issue", autospec=True),
        )
        self.assertFalse(row["dte_receipt_folio"])
        self.assertFalse(row["dte_receipt_barcode"])

    def test_unrenderable_stamp_keeps_the_sale_and_its_folio(self):
        render = patch(
            "odoo.addons.l10n_cl_dte_report.models.electronic_document"
            ".render_ted_barcode",
            side_effect=ValidationError("Synthetic PDF417 failure"),
        )
        with self.assertLogs(
            "odoo.addons.l10n_cl_dte_pos.models.pos_order", "WARNING"
        ) as logs:
            row = self._sync_as_cashier("session_summary", render)
        self.assertEqual(row["dte_receipt_folio"], 840)
        self.assertFalse(row["dte_receipt_barcode"])
        self.assertIn("could not render", logs.output[0])
        order = self.env["pos.order"].browse(row["id"])
        self.assertEqual(order.state, "paid")
        self.assertEqual(order.dte_issuance_state, "queued")

    def test_order_read_survives_a_signature_that_is_not_xml(self):
        order = self.env["pos.order"].browse(
            self._sync_as_cashier("session_summary")["id"]
        )
        content = base64.b64encode(b"synthetic signature")
        artifact = SimpleNamespace(
            action_verify_integrity=lambda: True,
            with_context=lambda **kwargs: SimpleNamespace(content=content),
        )
        documents = type(self.env["l10n_cl.electronic.document"])
        order.invalidate_recordset()
        with (
            patch.object(documents, "_get_signed_artifact", return_value=artifact),
            self.assertLogs("odoo.addons.l10n_cl_dte_pos.models.pos_order", "WARNING"),
        ):
            [row] = order.read(["dte_receipt_folio", "dte_receipt_barcode"])
        self.assertEqual(row["dte_receipt_folio"], 840)
        self.assertFalse(row["dte_receipt_barcode"])
