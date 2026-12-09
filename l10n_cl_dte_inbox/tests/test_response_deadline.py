# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.addons.l10n_cl_dte_gateway.services.certification_auth import (
    SiiTransportError,
)
from odoo.addons.l10n_cl_dte_gateway.services.claim_registry import (
    SiiClaimRegistryClient,
)
from odoo.exceptions import UserError
from odoo.tests import TransactionCase

dt = fields.Datetime.to_datetime


class TestResponseDeadline(TransactionCase):
    """The eight-day window of Ley 19.983 counts from the SII reception."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        manager = cls.env.ref("l10n_cl_dte_core.group_dte_manager")
        cls.env.user.sudo().write({"groups_id": [(4, manager.id)]})
        cls.company.partner_id.vat = "66666666-6"

    def _document(self, environment="production", code="33", folio=12, issued=None):
        issued = issued or fields.Date.context_today(self.env.user)
        xml = (
            '<DTE xmlns="http://www.sii.cl/SiiDte"><Documento ID="D"><Encabezado>'
            f"<IdDoc><TipoDTE>{code}</TipoDTE><Folio>{folio}</Folio>"
            f"<FchEmis>{issued}</FchEmis></IdDoc>"
            "<Emisor><RUTEmisor>76000000-0</RUTEmisor></Emisor>"
            "<Receptor><RUTRecep>66666666-6</RUTRecep></Receptor>"
            "</Encabezado></Documento></DTE>"
        ).encode()
        document = self.env["l10n_cl.incoming.dte"]._import_xml(xml)
        self.env.cr.execute(
            "UPDATE l10n_cl_incoming_dte SET sii_environment = %s WHERE id = %s",
            [environment, document.id],
        )
        document.invalidate_recordset()
        return document

    def _reception(self, **kwargs):
        return patch.object(SiiClaimRegistryClient, "reception_date", **kwargs)

    def test_reception_is_stored_in_utc_and_deadline_keeps_chile_wall_time(self):
        """Chile moves to summer time on 2026-09-06: UTC-4 before, UTC-3 after."""
        document = self._document()
        with self._reception(return_value=dt("2026-09-01 10:00:00")) as call:
            document.action_fetch_sii_reception()

        _company, issuer, code, folio = call.call_args.args
        self.assertEqual((issuer, code, folio), ("76000000-0", "33", 12))
        self.assertEqual(document.sii_received_at, dt("2026-09-01 14:00:00"))
        self.assertEqual(document.response_deadline, dt("2026-09-09 13:00:00"))
        self.assertEqual(document.response_window, "closed")

    def test_window_state_follows_the_deadline(self):
        now = fields.Datetime.now()
        for received, state in (
            (now - timedelta(days=1), "open"),
            (now - timedelta(days=7), "closing"),
            (now - timedelta(days=9), "closed"),
        ):
            with self.subTest(state=state):
                document = self._document(folio=100 + len(state))
                document._write_internal({"sii_received_at": received})
                self.assertEqual(document.response_window, state)
        self.assertEqual(self._document(folio=99).response_window, "unknown")

    def test_cron_fetches_recent_registry_documents_only(self):
        today = fields.Date.context_today(self.env.user)
        wanted = self._document(folio=1)
        demo = self._document("demo", folio=2)
        guide = self._document(code="52", folio=3)
        old = self._document(folio=4, issued=today - timedelta(days=40))
        unknown = self._document(folio=5)
        answers = {1: dt("2026-12-02 09:00:00"), 5: None}
        with self._reception(
            side_effect=lambda _c, _v, _code, folio: answers[folio]
        ) as call:
            self.env["l10n_cl.incoming.dte"]._cron_fetch_sii_reception()

        self.assertEqual(sorted(c.args[3] for c in call.call_args_list), [1, 5])
        self.assertEqual(wanted.sii_received_at, dt("2026-12-02 12:00:00"))
        for document in demo | guide | old | unknown:
            self.assertFalse(document.sii_received_at)

    def test_cron_survives_registry_failures(self):
        failing = self._document(folio=1)
        working = self._document(folio=2)

        def answer(_company, _vat, _code, folio):
            if folio == 1:
                raise SiiTransportError("synthetic connection reset")
            return dt("2026-12-02 09:00:00")

        with self._reception(side_effect=answer):
            self.env["l10n_cl.incoming.dte"]._cron_fetch_sii_reception()

        self.assertFalse(failing.sii_received_at)
        self.assertTrue(working.sii_received_at)

    def test_manual_check_reports_failures_and_demo(self):
        document = self._document()
        with (
            self._reception(side_effect=SiiTransportError("synthetic reset")),
            self.assertRaisesRegex(UserError, "synthetic reset"),
        ):
            document.action_fetch_sii_reception()
        with (
            self._reception(return_value=None),
            self.assertRaisesRegex(UserError, "has no reception date for"),
        ):
            document.action_fetch_sii_reception()
        with self.assertRaisesRegex(UserError, "SII modes"):
            self._document("demo", folio=50).action_fetch_sii_reception()
