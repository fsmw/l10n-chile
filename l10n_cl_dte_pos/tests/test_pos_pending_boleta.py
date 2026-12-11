# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from decimal import Decimal
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)

from .common import PosBoletaCashierCase

POS_ORDER_LOGGER = "odoo.addons.l10n_cl_dte_pos.models.pos_order"


@tagged("post_install", "-at_install")
class TestPosPendingBoleta(PosBoletaCashierCase):
    """A sale whose boleta cannot be issued is kept, and its session waits."""

    def _pending_sale(self, mode):
        documents = self.env["l10n_cl.electronic.document"].sudo()
        document_count = documents.search_count([])
        with self.assertLogs(POS_ORDER_LOGGER, "WARNING"):
            row = self._sync_as_cashier(mode, caf=False)
        order = self.env["pos.order"].browse(row["id"])
        self.assertIn("CAF", order.dte_issuance_error)
        self.assertEqual(row["dte_issuance_error"], order.dte_issuance_error)
        self.assertFalse(row["dte_receipt_folio"])
        self.assertFalse(order._get_pos_dte_documents())
        self.assertEqual(documents.search_count([]), document_count)
        self.assertEqual(order.session_id, self.config.current_session_id)
        self.assertEqual(order.amount_paid, order.amount_total)
        return order

    def _load_caf(self):
        self.validate_authorization(document_code="39", folio_start=840, folio_end=845)

    def test_summary_sale_is_saved_when_its_boleta_cannot_be_issued(self):
        order = self._pending_sale("session_summary")
        self.assertEqual(order.state, "paid")
        self.assertFalse(order.account_move)

    def test_invoiced_sale_keeps_its_posted_invoice_pending(self):
        order = self._pending_sale("per_order_invoice")
        self.assertEqual(order.state, "invoiced")
        self.assertEqual(order.account_move.state, "posted")
        self.assertFalse(order.account_move.dte_document_ids)

    def test_pending_boleta_blocks_close_until_it_is_issued(self):
        order = self._pending_sale("session_summary")
        session = order.session_id.with_user(self.cashier)
        result = session._cannot_close_session()
        self.assertFalse(result["successful"])
        self.assertFalse(result["redirect"])
        self.assertIn(order.pos_reference, result["message"])
        self.assertIn("CAF", result["message"])
        with self.assertRaises(UserError) as caught, self.cr.savepoint():
            session.action_pos_session_closing_control()
        self.assertIn(order.pos_reference, str(caught.exception))
        self.assertEqual(session.state, "opened")

        self._load_caf()
        self.assertFalse(session._cannot_close_session())
        self.assertEqual(order._get_pos_dte_documents().preparation_state, "queued")
        self.assertFalse(order.dte_issuance_error)
        self.assertTrue(session.close_session_from_ui()["successful"])
        self.assertEqual(session.state, "closed")

    def test_invoiced_pending_boleta_is_issued_while_closing(self):
        order = self._pending_sale("per_order_invoice")
        session = order.session_id.with_user(self.cashier)
        # Without cash control the POS leaves the session in closing control
        # before it asks the server to close.
        session.update_closing_control_state_session("")
        self.assertFalse(session.close_session_from_ui()["successful"])

        self._load_caf()
        self.assertTrue(session.close_session_from_ui()["successful"])
        self.assertEqual(session.state, "closed")
        self.assertEqual(
            order.account_move.dte_document_ids.preparation_state, "queued"
        )
        self.assertFalse(order.dte_issuance_error)

    def test_dte_user_issues_the_pending_boleta_from_the_order(self):
        order = self._pending_sale("session_summary")
        with self.assertRaises(UserError), self.cr.savepoint():
            order.action_issue_pending_dte()
        self.assertTrue(order.dte_issuance_error)

        self._load_caf()
        order.action_issue_pending_dte()
        self.assertEqual(order._get_pos_dte_documents().folio, 840)
        self.assertFalse(order.dte_issuance_error)

    def test_unexpected_issuance_error_still_rolls_back_the_sale(self):
        orders = self.env["pos.order"].sudo()
        order_count = orders.search_count([])
        failure = patch.object(
            type(self.env["pos.order"]),
            "_issue_pos_boleta_if_required",
            side_effect=RuntimeError("Synthetic programming error"),
        )
        with self.assertRaises(RuntimeError), self.cr.savepoint():
            self._sync_as_cashier("session_summary", failure)
        self.assertEqual(orders.search_count([]), order_count)

    def test_order_data_error_still_refuses_the_sale(self):
        """The cashier corrects order data on screen; it never stays pending."""
        self.cash_pm1.l10n_cl_dte_boleta_payment_method = "1"
        over_135_uf = patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit_for",
            return_value=Decimal(1),
        )
        self._assert_refused_at_sync(
            "must map to one SII code",
            "session_summary",
            over_135_uf,
            payments=[(self.cash_pm1, 60), (self.bank_pm1, 59)],
        )

    def test_failure_after_the_folio_leaves_no_trace_and_keeps_the_folio(self):
        documents = self.env["l10n_cl.electronic.document"].sudo()
        document_count = documents.search_count([])
        failure = patch.object(
            DteIssuanceService,
            "_enqueue_prepared",
            side_effect=UserError("Synthetic queue refusal"),
        )
        with self.assertLogs(POS_ORDER_LOGGER, "WARNING"):
            row = self._sync_as_cashier("session_summary", failure)
        order = self.env["pos.order"].browse(row["id"])
        self.assertIn("Synthetic queue refusal", order.dte_issuance_error)
        self.assertEqual(documents.search_count([]), document_count)
        self.assertFalse(order._get_pos_dte_documents())

        order.action_issue_pending_dte()
        self.assertEqual(order._get_pos_dte_documents().folio, 840)

    def _assert_refused_at_sync(self, message, mode, *patches, **kwargs):
        orders = self.env["pos.order"].sudo()
        order_count = orders.search_count([])
        with self.assertRaisesRegex(UserError, message), self.cr.savepoint():
            self._sync_as_cashier(mode, *patches, **kwargs)
        self.assertEqual(orders.search_count([]), order_count)

    def test_zero_value_sale_is_refused_instead_of_left_pending(self):
        """An order that can never be issued must not block its session."""
        self.taxable_product.sudo().lst_price = 0
        self._assert_refused_at_sync("zero-value orders", "session_summary")

    def test_invoiced_sale_with_cash_rounding_is_refused_at_sync(self):
        """Every boleta invoice with cash rounding is refused at issuance."""
        rounding = self.env["account.cash.rounding"].create(
            {
                "name": "Synthetic CLP 10",
                "rounding": 10,
                "strategy": "add_invoice_line",
                "profit_account_id": self.company_data["default_account_revenue"].id,
                "loss_account_id": self.company_data["default_account_expense"].id,
                "rounding_method": "HALF-UP",
            }
        )
        self.config.write(
            {
                "cash_rounding": True,
                "rounding_method": rounding.id,
                "only_round_cash_method": False,
            }
        )
        self._assert_refused_at_sync("Cash rounding", "per_order_invoice")
