# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import json
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)
from odoo.addons.point_of_sale.tests.common import TestPoSCommon

VAT_DEBIT = "IVA Debito Fiscal"
TAXED_SALES = "Ventas Netas Gravadas con IVA"


@tagged("post_install", "-at_install")
class TestF29PosSummary(TestPoSCommon):
    """POS boletas booked by the session close entry reach the F29 boxes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.company.sudo().write(
            {
                "country_id": cls.env.ref("base.cl").id,
                "currency_id": cls.env.ref("base.CLP").id,
                "dte_sii_environment": "demo",
            }
        )
        cls.env.user.sudo().groups_id += cls.env.ref(
            "l10n_cl_dte_core.group_dte_manager"
        )
        cls.config = cls.basic_config
        cls.config.pricelist_id.currency_id = cls.env.ref("base.CLP")
        cls.config.pricelist_id.item_ids.unlink()
        cls.tax_19 = cls.taxes["tax7"]
        cls.tax_19.sudo().write(
            {"amount": 19, "price_include_override": "tax_excluded", "name": "VAT 19"}
        )
        cls._tag_tax(cls.tax_19.sudo())
        cls.taxed_product = cls.create_product(
            "Taxed POS Product", cls.categ_basic, 1000, tax_ids=[cls.tax_19.id]
        )
        cls.exempt_product = cls.create_product(
            "Exempt POS Product", cls.categ_basic, 500, tax_ids=[]
        )
        cls.config.payment_method_ids.write({"l10n_cl_dte_boleta_payment_method": "2"})

    @classmethod
    def _tag_tax(cls, tax):
        """Give the test tax the l10n_cl report tags of the sale VAT 19%."""
        tags = cls.env["account.account.tag"].with_context(active_test=False)
        country = cls.env.ref("base.cl").id

        def tag(name, negate):
            return tags.search(
                tags._get_tax_tags_domain(name, country)
                + [("tax_negate", "=", negate)],
                limit=1,
            )

        for line in tax.invoice_repartition_line_ids:
            name = VAT_DEBIT if line.repartition_type == "tax" else TAXED_SALES
            line.tag_ids = [Command.set(tag(name, False).ids)]
        for line in tax.refund_repartition_line_ids:
            name = VAT_DEBIT if line.repartition_type == "tax" else TAXED_SALES
            line.tag_ids = [Command.set(tag(name, True).ids)]

    def setUp(self):
        super().setUp()
        self.folio = 800
        issue = patch.object(
            DteIssuanceService, "issue", autospec=True, side_effect=self._issue
        )
        issue.start()
        self.addCleanup(issue.stop)

    # Synthetic fiscal transport: queued evidence with an intact snapshot.

    def _artifact(self, document, role, raw):
        return (
            self.env["l10n_cl.electronic.artifact"]
            .sudo()
            .create(
                {
                    "document_id": document.id,
                    "role": role,
                    "content": base64.b64encode(raw),
                    "mimetype": "application/json"
                    if role == "source_snapshot"
                    else "application/xml",
                }
            )
        )

    def _issue(self, service, source, adapter, code):
        source = source.sudo()
        order = source if source._name == "pos.order" else source.pos_order_ids
        self.folio += 1
        document = (
            self.env["l10n_cl.electronic.document"]
            .sudo()
            .create(
                {
                    "name": "Synthetic POS boleta",
                    "company_id": source.company_id.id,
                    "sii_environment": "demo",
                    "document_code": code,
                    "source_key": adapter.source_key(source, code),
                    **adapter.document_source_values(source),
                }
            )
        )
        document.action_record_transition(
            "authorized",
            "synthetic_authorized",
            artifact_id=self._artifact(document, "caf_source", b"synthetic").id,
        )
        document.action_record_transition(
            "numbered", "synthetic_numbered", folio_number=self.folio
        )
        snapshot = {
            "document_code": code,
            "folio": self.folio,
            "totals": {"total": str(int(order.amount_total))},
        }
        evidence = self._artifact(
            document,
            "source_snapshot",
            json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode(),
        )
        document.action_record_source_snapshot(evidence.id)
        for state, role in (
            ("prepared", "unsigned_xml"),
            ("signed", "signed_xml"),
            ("queued", "sii_request"),
        ):
            document.action_record_transition(
                state,
                "synthetic_" + state,
                artifact_id=self._artifact(document, role, b"synthetic XML").id,
            )
        return document

    # POS flow helpers.

    def _sell(self, product, quantity=1):
        data = self.create_ui_order_data([(product, quantity)], customer=self.customer)
        response = self.env["pos.order"].sync_from_ui([data])
        return self.env["pos.order"].browse(response["pos.order"][0]["id"])

    def _close(self, session):
        cash = session.payment_method_ids.filtered("is_cash_count")[:1]
        amount = sum(
            session.order_ids.payment_ids.filtered(
                lambda payment: payment.payment_method_id == cash
            ).mapped("amount")
        )
        session.post_closing_cash_details(amount)
        session.close_session_from_ui()
        self.assertEqual(session.state, "closed")
        self.assertEqual(session.move_id.state, "posted")

    def _report(self):
        today = fields.Date.context_today(self.env.user)
        report = self.env["l10n_cl.f29.report"].create(
            {
                "company_id": self.company.id,
                "year": today.year,
                "month": str(today.month),
            }
        )
        report.action_compute()
        return report

    def _box(self, report, xmlid):
        box = self.env.ref(f"l10n_cl_dte_tax_reports.f29_box_{xmlid}")
        line = report.line_ids.filtered(lambda line: line.box_id == box)
        return line.count, line.amount

    def _ledger_vat_debit(self, moves):
        """Tax-report balance of the VAT debit tags booked on ``moves``."""
        box = self.env.ref("l10n_cl_dte_tax_reports.f29_box_sale_receipt")
        tags = box._get_tags()
        amount = 0.0
        for line in moves.line_ids.filtered("tax_repartition_line_id"):
            line_sign = -1 if line.tax_tag_invert else 1
            for tag in line.tax_tag_ids & tags:
                amount += line.balance * line_sign * (-1 if tag.tax_negate else 1)
        return amount

    # Tests.

    def test_summary_session_boletas_reach_the_f29(self):
        self.company.sudo().dte_pos_accounting_mode = "session_summary"
        self.open_new_session()
        session = self.pos_session
        taxed = self._sell(self.taxed_product)
        exempt = self._sell(self.exempt_product)
        self.assertEqual(taxed.dte_document_ids.document_code, "39")
        self.assertEqual(exempt.dte_document_ids.document_code, "41")
        self.assertFalse((taxed | exempt).account_move)
        self._close(session)
        self.assertEqual(self._ledger_vat_debit(session.move_id), 190.0)

        report = self._report()

        self.assertEqual(self._box(report, "sale_receipt"), (1, 190.0))
        self.assertEqual(self._box(report, "sale_exempt"), (1, 500.0))
        self.assertEqual(report.total_debits, 190.0)
        self.assertEqual(report.ppm_base, 1500.0)

    def test_per_order_invoices_are_not_counted_twice(self):
        self.company.sudo().dte_pos_accounting_mode = "per_order_invoice"
        self.open_new_session()
        session = self.pos_session
        taxed = self._sell(self.taxed_product)
        self.assertEqual(taxed.account_move.l10n_latam_document_type_id.code, "39")
        self._close(session)

        report = self._report()

        self.assertEqual(self._box(report, "sale_receipt"), (1, 190.0))
        self.assertEqual(report.total_debits, 190.0)
        self.assertEqual(report.ppm_base, 1000.0)

    def test_open_summary_session_is_not_reported_yet(self):
        self.company.sudo().dte_pos_accounting_mode = "session_summary"
        self.open_new_session()
        self._sell(self.taxed_product)

        report = self._report()

        self.assertEqual(self._box(report, "sale_receipt"), (0, 0.0))
        self.assertEqual(report.ppm_base, 0.0)
