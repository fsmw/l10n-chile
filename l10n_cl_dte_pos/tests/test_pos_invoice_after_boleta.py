# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from decimal import Decimal
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_account.services.dte_issuance_service import (
    DteIssuanceService,
)
from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_pos.services.pos_boleta_issuance_adapter import (
    PosBoletaIssuanceAdapter,
)
from odoo.addons.l10n_cl_dte_signing.tests.common import SigningTestCase
from odoo.addons.point_of_sale.tests.common import TestPoSCommon

ALREADY_HAS_BOLETA = "already has its boleta"


@tagged("post_install", "-at_install")
class TestPosInvoiceAfterBoleta(TestPoSCommon, SigningTestCase):
    """A summary-mode sale keeps one boleta, even if someone invoices it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.company.sudo().write(
            {
                "country_id": cls.env.ref("base.cl").id,
                "currency_id": cls.env.ref("base.CLP").id,
                "dte_sii_environment": "demo",
                "dte_sii_activity_code": "620200",
                "l10n_cl_activity_description": "Synthetic POS services",
                "dte_pos_accounting_mode": "session_summary",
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
        cls.tax_19.write({"amount": 19, "name": "POS invoice test VAT 19%"})
        cls.product = cls.create_product(
            "Taxable DTE Product", cls.categ_basic, 1190, tax_ids=[cls.tax_19.id]
        )
        cls.config = cls.basic_config
        cls.config.pricelist_id.currency_id = cls.env.ref("base.CLP")
        cls.config.pricelist_id.item_ids.unlink()
        cls.config.write(
            {
                "cash_control": True,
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
        cls.dte_manager.sudo().write(
            {
                "company_id": cls.company.id,
                "company_ids": [Command.link(cls.company.id)],
                "groups_id": [
                    Command.link(cls.env.ref("point_of_sale.group_pos_user").id)
                ],
            }
        )
        cls.env = (
            cls.env["res.users"]
            .with_user(cls.dte_manager)
            .with_company(cls.company)
            .env
        )

    def setUp(self):
        super().setUp()
        self.authorization = self.validate_authorization(
            document_code="39", folio_start=830, folio_end=839
        )
        self.create_signing_profile()
        limit = patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit_for",
            return_value=Decimal("999999999"),
        )
        limit.start()
        self.addCleanup(limit.stop)
        self.open_new_session()

    def _paid_summary_order(self):
        order_data = self.create_ui_order_data(
            [(self.product, 1)], customer=self.customer
        )
        with patch.object(DteIssuanceService, "issue", autospec=True):
            response = self.env["pos.order"].sudo().sync_from_ui([order_data])
        order = (
            self.env["pos.order"]
            .sudo()
            .browse(response["pos.order"][0]["id"])
            .with_user(self.dte_manager)
            .with_company(self.company)
        )
        self.assertEqual(order.state, "paid")
        self.assertFalse(order.account_move)
        return order

    def _issue_order_boleta(self, order):
        document = DteIssuanceService().prepare(
            order.with_context(dte_caf_authorization_id=self.authorization.id),
            PosBoletaIssuanceAdapter(),
            "39",
        )
        self.assertEqual(order.dte_document_ids, document)
        return document

    def _invoice(self, order):
        return order.with_context(generate_pdf=False).action_pos_order_invoice()

    def test_summary_order_without_boleta_can_still_be_invoiced(self):
        order = self._paid_summary_order()

        self._invoice(order)

        self.assertEqual(order.state, "invoiced")
        self.assertEqual(order.account_move.state, "posted")
        self.assertEqual(order.account_move.l10n_latam_document_type_id.code, "39")
        self.assertTrue(order.account_move.dte_issuance_available)

    def test_summary_order_with_its_boleta_cannot_be_invoiced(self):
        order = self._paid_summary_order()
        boleta = self._issue_order_boleta(order)

        with self.assertRaisesRegex(UserError, ALREADY_HAS_BOLETA):
            self._invoice(order)

        self.assertEqual(order.state, "paid")
        self.assertFalse(order.account_move)
        self.assertEqual(order._get_pos_dte_documents(), boleta)

    def test_existing_invoice_of_an_order_with_its_boleta_issues_no_second(self):
        order = self._paid_summary_order()
        self._invoice(order)
        invoice = order.account_move
        self.assertEqual(invoice.state, "posted")
        # Reach the state an invoice created before this guard left behind:
        # an invoiced order that also issued its own summary boleta.
        boleta = self.create_document(
            document_code="39",
            source_pos_order_id=order.id,
            source_key=f"pos.order:{order.id}:type-39",
        )
        self.assertEqual(order.dte_document_ids, boleta)

        self.assertFalse(invoice.dte_issuance_available)
        with self.assertRaisesRegex(UserError, ALREADY_HAS_BOLETA):
            invoice.issue_dte()

        self.assertFalse(invoice.dte_document_ids)
        self.assertEqual(order._get_pos_dte_documents(), boleta)
