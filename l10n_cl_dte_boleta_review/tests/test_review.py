# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import base64
import hashlib
from contextlib import nullcontext
from email.message import EmailMessage
from unittest import TestCase
from unittest.mock import Mock, patch

import dkim
from cryptography.hazmat.primitives import serialization

from odoo.exceptions import UserError

from odoo.addons.l10n_cl_dte_signing.tests.common import SigningTestCase

from .. import fetchmail, portal, submission


class TestReview(SigningTestCase):
    def setUp(self):
        super().setUp()
        self.company.sudo().dte_sii_environment = "certification"
        self.company.partner_id.sudo().vat = "12345678-5"
        self.record = (
            self.env["l10n_cl.sii.envelope.submission"]
            .with_user(self.dte_manager)
            ._create_from_workflow(
                {
                    "name": "Test set",
                    "environment": "certification",
                    "company_id": self.company.id,
                    "boleta_kind": "set",
                    "idempotency_key": "test-review",
                    "request_filename": "set.xml",
                    "request_xml": base64.b64encode(b"<set/>"),
                    "request_digest": hashlib.sha256(b"<set/>").hexdigest(),
                }
            )
        )
        self.record._write_internal({"state": "accepted", "track_id": "000123"})
        self.mailbox = self.env["fetchmail.server"].new(
            {
                "l10n_cl_dte_company_id": self.company.id,
                "l10n_cl_dte_user_id": self.dte_manager.id,
            }
        )

    def receipt(self, state="SOK", track="123", number="77", vat="12345678-5"):
        msg = EmailMessage()
        msg["From"] = "siidte@sii.cl"
        msg.set_content("Review")
        msg.add_attachment(
            f"Rut de Empresa Emisora : {vat}\nIdentificador del Set : {number}\n"
            f"Tipo de Set : SET BOLETAS - Version 1\nIdentificador de Envio : {track}\n"
            f"Estado del Set : {state} - Resultado\n".encode(),
            maintype="application",
            subtype="octet-stream",
            filename="SETMAIL00077.txt",
        )
        return msg.as_bytes()

    def test_verifies_full_body_and_sii_signing_domain(self):
        raw = self.receipt().replace(b"\n", b"\r\n")
        key = self.caf_test_key
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
        public = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )

        def signed(domain, length=False):
            return dkim.sign(raw, b"test", domain, pem, length=length) + raw

        with patch.object(
            fetchmail, "_dns_key", return_value=b"p=" + base64.b64encode(public)
        ):
            self.assertEqual(fetchmail.parse_receipt(signed(b"sii.cl"))[3], "approved")
            self.assertFalse(fetchmail.parse_receipt(signed(b"example.org")))
            self.assertFalse(fetchmail.parse_receipt(signed(b"sii.cl", length=True)))
            self.assertFalse(
                fetchmail.parse_receipt(signed(b"sii.cl") + b"modified body")
            )

    def test_signed_result_must_match_and_is_idempotent(self):
        self.mailbox._import_dte_message(self.receipt())
        self.assertFalse(self.record.boleta_review_state)
        with patch.object(fetchmail, "_signed_by_sii", return_value=True):
            for kwargs in (
                {"vat": "11111111-1"},
                {"track": "124"},
                {"number": "76"},
                {"state": "NEW"},
            ):
                self.mailbox._import_dte_message(self.receipt(**kwargs))
                self.assertFalse(self.record.boleta_review_state)
            raw = self.receipt(state="SRH")
            self.mailbox._import_dte_message(raw)
            self.mailbox._import_dte_message(raw)
            self.mailbox._import_dte_message(self.receipt())
        self.assertEqual(self.record.boleta_review_state, "rejected")
        self.assertEqual(self.record.boleta_review_set, "77")
        self.assertEqual(base64.b64decode(self.record.boleta_review_receipt), raw)
        self.assertEqual(self.record.state, "accepted")

    def test_request_once_and_validate_eligibility(self):
        with patch.object(type(self.record), "with_delay") as delay:
            self.record.action_request_boleta_review()
            self.record.action_request_boleta_review()
            delay.return_value._job_request_boleta_review.assert_called_once_with()
        self.assertEqual(self.record.boleta_review_state, "queued")
        self.record._write_internal({"boleta_kind": "consumption"})
        with self.assertRaises(UserError):
            self.record.action_request_boleta_review()

    def test_job_dispatch_and_uncertainty(self):
        self.record._write_internal({"boleta_review_state": "queued"})
        with (
            patch.object(
                submission, "certificate_material", return_value=(b"cert", b"key")
            ),
            patch.object(
                type(self.env.registry), "cursor", return_value=nullcontext(self.env.cr)
            ),
            patch.object(submission, "SiiCafWebClient"),
            patch.object(submission, "activity_params"),
            patch.object(submission, "submit_review", side_effect=TimeoutError) as send,
        ):
            with TestCase.assertRaises(self, TimeoutError):
                self.record._job_request_boleta_review()
            self.record.invalidate_recordset()
            self.assertEqual(self.record.boleta_review_state, "unknown")
            self.record._job_request_boleta_review()
            self.assertEqual(send.call_count, 1)
            send.side_effect = None
            self.record._write_internal({"boleta_review_state": "queued"})
            self.record._job_request_boleta_review()
            self.record.invalidate_recordset()
            self.assertEqual(self.record.boleta_review_state, "pending")

    def test_portal_contract(self):
        client = Mock()
        request = client.transport.request
        request.return_value.status = 200
        request.return_value.body = b'//OK[0,1,["java.lang.Integer/3438268394"],0,7]'
        session = Mock()
        params = portal.activity_params(client, session, "12345678-5")
        self.assertEqual(params[-1], (portal.STRING, "91"))
        request.return_value.body = b'//OK[1,["1"],0,7]'
        portal.submit_review(client, session, params, "000123")
        self.assertEqual(request.call_args.args[:2], ("POST", portal.BASE + "facade"))
        self.assertEqual(
            request.call_args.kwargs["body"].decode().split("|")[6:],
            [
                "ingresarTrackId",
                portal.INTEGER,
                portal.STRING,
                "5",
                "91",
                "123",
                "1",
                "2",
                "3",
                "4",
                "7",
                "5",
                "6",
                "6",
                "6",
                "5",
                "6",
                "6",
                "5",
                "12345678",
                "7",
                "0",
                "8",
                "0",
                "0",
                "9",
                "",
            ],
        )
        request.return_value.body = b'//OK[1,["errorEstado"],0,7]'
        with self.assertRaises(ValueError):
            portal.submit_review(client, session, params, "123")
