# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from .common import HEADER_SUPPLIER_RUT, UNKNOWN_SUPPLIER_RUT, RcvInboxCase

OLD_ATTEMPT = "2020-01-01 00:00:00"
RECENT_ATTEMPT = "2030-01-01 00:00:00"


@tagged("post_install", "-at_install")
class TestRcvAutoDraftBacklog(RcvInboxCase):
    """Failing purchases never keep new ones from their automatic draft."""

    def run_cron(self, batch_size):
        documents = self.env["l10n_cl.dte.rcv.document"].sudo()
        return documents._cron_create_rcv_drafts(batch_size=batch_size)

    def purchases(self):
        # The unknown suppliers sort first, as a backlog of old failures would.
        sync = self.read_rcv(
            [
                self.row(601, UNKNOWN_SUPPLIER_RUT),
                self.row(602, UNKNOWN_SUPPLIER_RUT),
                self.row(603, HEADER_SUPPLIER_RUT),
            ]
        )
        by_folio = {document.folio: document for document in sync.document_ids}
        return by_folio["601"], by_folio["602"], by_folio["603"]

    def set_attempt(self, document, when):
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE l10n_cl_dte_rcv_document SET write_date = %s WHERE id = %s",
            [when, document.id],
        )
        document.invalidate_recordset(["write_date"])

    def test_failed_purchases_do_not_block_new_drafts(self):
        first, second, header = self.purchases()
        self.enable_auto_drafts()
        self.assertEqual(self.run_cron(2), 0)
        self.assertTrue(first.dte_rcv_draft_error and second.dte_rcv_draft_error)
        self.assertFalse(header.move_id)
        self.assertEqual(self.run_cron(2), 1)
        self.assertTrue(header.move_id)
        self.assertEqual(header.reconciliation_state, "matched")
        self.assertEqual(first.reconciliation_state, "missing")

    def test_failed_purchases_are_retried_oldest_attempt_first(self):
        first, second, _header = self.purchases()
        self.enable_auto_drafts()
        self.run_cron(3)
        self.set_attempt(first, RECENT_ATTEMPT)
        self.set_attempt(second, OLD_ATTEMPT)
        self.assertEqual(self.run_cron(1), 0)
        self.assertNotEqual(str(second.write_date), OLD_ATTEMPT)
        self.assertEqual(str(first.write_date), RECENT_ATTEMPT)
        self.assertIn(UNKNOWN_SUPPLIER_RUT, second.dte_rcv_draft_error)

    def test_failed_purchase_still_gets_its_draft_once_it_can(self):
        first, _second, _header = self.purchases()
        self.enable_auto_drafts()
        self.run_cron(3)
        self.assertTrue(first.dte_rcv_draft_error)
        # The missing supplier is created: the next run drafts the purchase.
        self.env["res.partner"].sudo().create(
            {
                "name": "Synthetic Late Supplier",
                "is_company": True,
                "vat": UNKNOWN_SUPPLIER_RUT,
                "country_id": self.env.ref("base.cl").id,
                "l10n_latam_identification_type_id": self.env.ref("l10n_cl.it_RUT").id,
                "l10n_cl_sii_taxpayer_type": "1",
            }
        )
        self.run_cron(3)
        self.assertTrue(first.move_id)
        self.assertFalse(first.dte_rcv_draft_error)
