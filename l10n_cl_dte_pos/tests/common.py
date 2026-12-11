# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from contextlib import ExitStack
from decimal import Decimal
from unittest.mock import patch

from odoo import Command
from odoo.tests.common import new_test_user

from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_report.tests.common import use_compact_caf_key
from odoo.addons.l10n_cl_dte_signing.tests.common import SigningTestCase
from odoo.addons.point_of_sale.tests.common import TestPoSCommon


class PosBoletaCashierCase(TestPoSCommon, SigningTestCase):
    """A Chilean demo company whose cashier issues real boletas from the POS."""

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

    def setUp(self):
        super().setUp()
        limit = patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit_for",
            return_value=Decimal(999999999),
        )
        limit.start()
        self.addCleanup(limit.stop)

    def _sync_as_cashier(self, mode, *patches, caf=True, payments=None):
        """Sell one taxable product through the POS sync and return its row."""
        self.company.sudo().dte_pos_accounting_mode = mode
        if caf:
            self.validate_authorization(
                document_code="39", folio_start=840, folio_end=845
            )
        self.create_signing_profile()
        self.open_new_session()
        order_data = self.create_ui_order_data(
            [(self.taxable_product, 1)], customer=self.customer, payments=payments
        )
        with ExitStack() as stack:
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
