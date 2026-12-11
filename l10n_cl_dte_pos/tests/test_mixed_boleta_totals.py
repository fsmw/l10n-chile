# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import json
from decimal import Decimal
from unittest.mock import patch

from lxml import etree

from odoo import Command
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_account.services.dte_issuance_service import (
    DteIssuanceService,
)
from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_boleta.tests.sii_amounts import (
    assert_sii_boleta_amounts,
)
from odoo.addons.l10n_cl_dte_pos.services.pos_boleta_issuance_adapter import (
    PosBoletaIssuanceAdapter,
)
from odoo.addons.l10n_cl_dte_signing.tests.common import SigningTestCase
from odoo.addons.point_of_sale.tests.common import TestPoSCommon


@tagged("post_install", "-at_install")
class TestMixedPosBoletaTotals(TestPoSCommon, SigningTestCase):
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
        cls.tax_19.write({"amount": 19, "name": "POS mixed test VAT 19%"})
        cls.taxable_product = cls.create_product(
            "Taxable DTE Product",
            cls.categ_basic,
            100,
            tax_ids=[cls.tax_19.id],
        )
        cls.exempt_product = cls.create_product(
            "Exempt DTE Product",
            cls.categ_basic,
            500,
            tax_ids=[],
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
        cls.env = (
            cls.env["res.users"]
            .with_user(cls.dte_manager)
            .with_company(cls.company)
            .env
        )

    def test_mixed_summary_boleta_reconciles_snapshot_and_signed_xml(self):
        self.company.sudo().dte_pos_accounting_mode = "session_summary"
        authorization = self.validate_authorization(
            document_code="39", folio_start=820, folio_end=825
        )
        self.create_signing_profile()
        self.open_new_session()
        order_data = self.create_ui_order_data(
            [(self.taxable_product, 1), (self.exempt_product, 1)],
            customer=self.customer,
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
        self.assertFalse(order.account_move)
        self.assertFalse(order.env.su)
        self.assertTrue(order.has_access("read") and order.has_access("write"))
        self.assertEqual(order.amount_total, 619)
        original_totals = (order.amount_total, order.amount_tax)

        adapter = PosBoletaIssuanceAdapter()
        with patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit_for",
            return_value=Decimal("999999999"),
        ):
            document = DteIssuanceService().prepare(
                order.with_context(dte_caf_authorization_id=authorization.id),
                adapter,
                "39",
            )

        snapshot_artifact = document.artifact_ids.filtered(
            lambda artifact: artifact.role == "source_snapshot"
        )
        snapshot = json.loads(base64.b64decode(snapshot_artifact.content))
        self.assertEqual(
            snapshot["totals"],
            {
                "net": "100",
                "exempt": "500",
                "vat_rate": "19",
                "vat": "19",
                "total": "619",
            },
        )

        signed_artifact = document.artifact_ids.filtered(
            lambda artifact: artifact.role == "signed_xml"
        )
        signed_xml = base64.b64decode(signed_artifact.content, validate=True)
        adapter.validate_document(signed_xml)
        root = etree.fromstring(signed_xml)
        namespace = {"sii": "http://www.sii.cl/SiiDte"}
        self.assertEqual(root.findtext(".//sii:MntNeto", namespaces=namespace), "100")
        self.assertEqual(root.findtext(".//sii:MntExe", namespaces=namespace), "500")
        self.assertEqual(root.findtext(".//sii:IVA", namespaces=namespace), "19")
        self.assertEqual(root.findtext(".//sii:MntTotal", namespaces=namespace), "619")
        self.assertEqual((order.amount_total, order.amount_tax), original_totals)
        self.assertEqual(document.preparation_state, "signed")
        self.assertFalse(
            self.env["l10n_cl.electronic.submission"].search(
                [("document_id", "=", document.id)]
            ),
            "prepare() must not enqueue or send the DTE",
        )

    # SII boleta rule: details carry VAT-included amounts, there is no
    # IndMntNeto, MntNeto is (MntTotal - MntExe) / 1.19 rounded and IVA is the
    # taxable gross minus MntNeto. With net details and IndMntNeto the SII
    # accepts these baskets with objections, or the POS cannot issue them.

    def _vat_included_products(self, prices):
        tax = (
            self.env["account.tax"]
            .sudo()
            .create(
                {
                    "name": "POS test VAT 19% included",
                    "amount": 19,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "price_include_override": "tax_included",
                    "company_id": self.company.id,
                }
            )
        )
        return [
            self.env["product.product"]
            .sudo()
            .create(
                {
                    "name": f"VAT included product {price}",
                    "available_in_pos": True,
                    "categ_id": self.categ_basic.id,
                    "lst_price": price,
                    "taxes_id": [Command.set([tax.id] if taxable else [])],
                    "company_id": self.company.id,
                }
            )
            for price, taxable in prices
        ]

    def _issue_summary_sale(self, product_quantities, folio):
        """Sell as the POS UI does (CLP lines, VAT rounded globally) and issue."""
        self.company.sudo().write(
            {
                "dte_pos_accounting_mode": "session_summary",
                "tax_calculation_rounding_method": "round_globally",
            }
        )
        authorization = self.validate_authorization(
            document_code="39", folio_start=folio, folio_end=folio + 5
        )
        self.create_signing_profile()
        self.open_new_session()
        order_data = self.create_ui_order_data(
            product_quantities, customer=self.customer
        )
        currency = self.company.currency_id
        for _command, _record_id, line in order_data["lines"]:
            line["price_subtotal"] = currency.round(line["price_subtotal"])
            line["price_subtotal_incl"] = currency.round(line["price_subtotal_incl"])
        with patch.object(DteIssuanceService, "issue", autospec=True):
            response = self.env["pos.order"].sudo().sync_from_ui([order_data])
        order = (
            self.env["pos.order"]
            .sudo()
            .browse(response["pos.order"][0]["id"])
            .with_user(self.dte_manager)
            .with_company(self.company)
        )
        # The test helper adds per-line taxes; the POS UI rounds VAT globally.
        order.sudo()._compute_prices()
        with patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit_for",
            return_value=Decimal("999999999"),
        ):
            document = DteIssuanceService().prepare(
                order.with_context(dte_caf_authorization_id=authorization.id),
                PosBoletaIssuanceAdapter(),
                "39",
            )
        signed_xml = base64.b64decode(
            document.artifact_ids.filtered(
                lambda artifact: artifact.role == "signed_xml"
            ).content,
            validate=True,
        )
        PosBoletaIssuanceAdapter().validate_document(signed_xml)
        return order, etree.fromstring(signed_xml)

    def test_vat_included_basket_derives_net_from_gross_total(self):
        oil, eggs, cheese = self._vat_included_products(
            [(2990, True), (3490, True), (3290, True)]
        )
        order, root = self._issue_summary_sale(
            [(oil, 1), (eggs, 1), (cheese, 1)], folio=870
        )
        self.assertEqual((order.amount_total, order.amount_tax), (9770, 1560))
        # The line nets add up to 8211; the SII derives 8210 from the total.
        self.assertEqual(sum(order.lines.mapped("price_subtotal")), 8211)
        assert_sii_boleta_amounts(
            self,
            root,
            {"MntNeto": "8210", "MntExe": None, "IVA": "1560", "MntTotal": "9770"},
            [("1", "2990"), ("1", "3490"), ("1", "3290")],
        )

    def test_vat_included_basket_with_exempt_line_reconciles_details(self):
        drink, eggs, top_up = self._vat_included_products(
            [(1990, True), (3490, True), (2000, False)]
        )
        _order, root = self._issue_summary_sale(
            [(drink, 1), (eggs, 1), (top_up, 1)], folio=880
        )
        assert_sii_boleta_amounts(
            self,
            root,
            {"MntNeto": "4605", "MntExe": "2000", "IVA": "875", "MntTotal": "7480"},
            [("1", "1990"), ("1", "3490"), ("1", "2000")],
        )

    def test_vat_included_quantities_keep_price_times_quantity(self):
        drink, bread = self._vat_included_products([(1990, True), (2490, True)])
        _order, root = self._issue_summary_sale([(drink, 3), (bread, 1.2)], folio=890)
        assert_sii_boleta_amounts(
            self,
            root,
            {"MntNeto": "7528", "MntExe": None, "IVA": "1430", "MntTotal": "8958"},
            [("3", "5970"), ("1.2", "2988")],
        )
