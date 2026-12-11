from datetime import timedelta

from freezegun import freeze_time

from odoo import fields
from odoo.exceptions import UserError, ValidationError

from .common import CafTestCase


class TestCafExpiry(CafTestCase):
    """Res. Ex. SII N° 58 (2017): CAFs of VAT credit documents last six months."""

    def _days_ago(self, days):
        return fields.Date.today() - timedelta(days=days)

    def test_vat_credit_caf_expires_180_days_after_authorization(self):
        authorized = self._days_ago(10)
        authorization = self.validate_authorization(
            document_code="33", date_from=authorized
        )

        self.assertEqual(authorization.date_to, authorized + timedelta(days=179))

    def test_earlier_expiry_entered_by_the_user_is_kept(self):
        authorized = self._days_ago(10)
        earlier = authorized + timedelta(days=30)
        authorization = self.validate_authorization(
            document_code="61", date_from=authorized, date_to=earlier
        )

        self.assertEqual(authorization.date_to, earlier)

    def test_caf_older_than_six_months_is_refused(self):
        authorization = self.create_authorization(
            document_code="56", date_from=self._days_ago(180)
        )

        with self.assertRaisesRegex(ValidationError, "six months"):
            authorization.action_validate_authorization()
        self.assertEqual(authorization.state, "draft")

    def test_last_day_of_validity_is_still_accepted(self):
        authorization = self.validate_authorization(
            document_code="33", date_from=self._days_ago(179)
        )

        self.assertEqual(authorization.date_to, fields.Date.today())

    def test_documents_without_vat_credit_do_not_expire(self):
        for index, code in enumerate(("34", "39", "41", "52", "110")):
            start = 200 + index * 10
            authorization = self.validate_authorization(
                document_code=code,
                folio_start=start,
                folio_end=start + 3,
                date_from=self._days_ago(300),
            )
            self.assertFalse(authorization.date_to, code)

    def test_expired_caf_reserves_no_folio(self):
        authorized = self._days_ago(10)
        authorization = self.validate_authorization(
            document_code="33", date_from=authorized
        )
        document = self.create_document(source_key="caf-expiry-reservation")

        with freeze_time(authorized + timedelta(days=180)):
            with self.assertRaisesRegex(UserError, "expired"):
                authorization.action_reserve_folio(document, "after-expiry")
        self.assertEqual(document.preparation_state, "draft")

    def test_existing_cafs_get_their_sii_expiry(self):
        """The upgrade fills the expiry of CAFs validated before this rule."""
        authorized = self._days_ago(10)
        invoice = self.validate_authorization(document_code="33", date_from=authorized)
        earlier = authorized + timedelta(days=20)
        note = self.validate_authorization(
            document_code="61", date_from=authorized, date_to=earlier
        )
        receipt = self.validate_authorization(
            document_code="39", date_from=self._days_ago(300)
        )
        draft = self.create_authorization(
            document_code="56", date_from=authorized, date_to=False
        )
        cafs = invoice | note | receipt | draft
        self.env.cr.execute(
            "UPDATE l10n_cl_caf_authorization SET date_to = NULL WHERE id IN %s",
            [tuple((invoice | draft).ids)],
        )
        cafs.invalidate_recordset(["date_to"])

        self.env["l10n_cl.caf.authorization"]._apply_sii_expiry_dates()

        expiry = authorized + timedelta(days=179)
        self.assertEqual(invoice.date_to, expiry)
        self.assertEqual(note.date_to, earlier)
        self.assertFalse(receipt.date_to)
        self.assertEqual(draft.date_to, expiry)
