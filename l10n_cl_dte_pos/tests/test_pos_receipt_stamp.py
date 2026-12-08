# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from contextlib import ExitStack
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)
from odoo.addons.l10n_cl_dte_report.tests.common import use_compact_caf_key
from odoo.addons.l10n_cl_dte_signing.tests.common import SigningTestCase
from odoo.addons.point_of_sale.tests.common import TestPoSCommon

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@tagged("post_install", "-at_install")
class TestPosReceiptStamp(TestPoSCommon, SigningTestCase):
    """The POS receipt receives the folio and SII stamp of the issued boleta."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        use_compact_caf_key(cls)
        cls.company = cls.company_data["company"]
        cls.company.sudo().write(
            {
                "country_id": cls.env.ref("base.cl").id,
                "currency_id": cls.env.ref("base.CLP").id,
                "dte_sii_environment": "demo",
                "dte_sii_activity_code": "620200",
                "l10n_cl_activity_description": "Synthetic POS services",
                "dte_sii_resolution_number": "80",
                "dte_sii_resolution_date": "2014-08-22",
            }
        )
        cls.company.partner_id.sudo().write(
            {
                "name": "Synthetic POS Issuer",
                "vat": "76864280-K",
                "street": "Test 1",
                "city": "Santiago",
            }
        )
        cls.tax_19 = cls.taxes["tax7"]
        cls.tax_19.write({"amount": 19, "name": "POS stamp test VAT 19%"})
        cls.taxable_product = cls.create_product(
            "Stamped DTE Product",
            cls.categ_basic,
            100,
            tax_ids=[cls.tax_19.id],
        )
        cls.config = cls.basic_config
        cls.config.pricelist_id.currency_id = cls.env.ref("base.CLP")
        cls.config.pricelist_id.item_ids.unlink()
        cls.config.write(
            {
                "payment_method_ids": [Command.link(cls.bank_pm1.id)],
                "available_pricelist_ids": [Command.set(cls.config.pricelist_id.ids)],
            }
        )
        cls.config.payment_method_ids.write({"l10n_cl_dte_boleta_payment_method": "2"})
        cls.customer.write(
            {
                "name": "Synthetic POS Receiver",
                "vat": "76864280-K",
                "country_id": cls.env.ref("base.cl").id,
            }
        )
        for user in (cls.dte_manager, cls.dte_user):
            user.sudo().write(
                {
                    "company_id": cls.company.id,
                    "company_ids": [Command.link(cls.company.id)],
                }
            )
        cls.dte_manager.sudo().write(
            {
                "groups_id": [
                    Command.link(cls.env.ref("l10n_cl_dte_core.group_dte_manager").id),
                    Command.link(cls.env.ref("point_of_sale.group_pos_user").id),
                ]
            }
        )
        cls.cashier = new_test_user(
            cls.env,
            login="stamp_cashier",
            groups=(
                "base.group_user,point_of_sale.group_pos_user,"
                "l10n_cl_dte_core.group_dte_user"
            ),
            company_id=cls.company.id,
        )
        cls.env = (
            cls.env["res.users"]
            .with_user(cls.dte_manager)
            .with_company(cls.company)
            .env
        )

    def _sync_as_cashier(self, mode, *patches):
        """Sell one taxable product through the POS sync and return its row."""
        self.company.sudo().dte_pos_accounting_mode = mode
        self.validate_authorization(document_code="39", folio_start=840, folio_end=845)
        self.create_signing_profile()
        self.open_new_session()
        order_data = self.create_ui_order_data(
            [(self.taxable_product, 1)], customer=self.customer
        )
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(
                    BoletaSnapshotService,
                    "_annual_135_uf_limit_for",
                    return_value=Decimal(999999999),
                )
            )
            for extra in patches:
                stack.enter_context(extra)
            response = (
                self.env["pos.order"]
                .with_user(self.cashier)
                .with_company(self.company)
                .sync_from_ui([order_data])
            )
        [row] = response["pos.order"]
        return row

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
