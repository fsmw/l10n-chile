# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from unittest.mock import patch

from odoo.tests import tagged

from ..services.certification_auth import SiiTransportError
from ..services.production_transport import ProductionSiiTransport
from .common_certification_request import FakeSiiSession, fake_sii
from .common_production_request import ProductionRequestCase
from .test_certification_submission_job import CertificationRequestCase
from .test_certification_transport import upload_response


@tagged("post_install", "-at_install")
class TestProductionNonContentUploadStatus(ProductionRequestCase):
    """Non-content DTEUpload STATUS codes keep the DTE retryable in error state."""

    def _receipt(self, status):
        return (
            upload_response(status=status)
            .replace(
                b"<RUTCOMPANY>12345678-5</RUTCOMPANY>",
                f"<RUTCOMPANY>{self.company.vat}</RUTCOMPANY>".encode(),
            )
            .replace(
                b"<RUTSENDER>12345678-5</RUTSENDER>",
                f"<RUTSENDER>{self.company.dte_sii_sender_vat}</RUTSENDER>".encode(),
            )
        )

    def test_non_content_status_codes_fail_as_retryable_transport_error(self):
        envelope = self.submission._prepare_production_request()
        raw_xml = base64.b64decode(envelope.with_context(bin_size=False).content)
        for status in ("1", "2", "3", "6", "99"):
            with self.subTest(status=status):
                transport = ProductionSiiTransport()
                with patch.object(
                    transport,
                    "authentication_factory",
                    return_value=self._fake_auth(self._receipt(status)),
                ):
                    with self.assertRaises(SiiTransportError) as ctx:
                        transport.send_envelope(
                            self.company, "production", raw_xml, "key-1"
                        )
                self.assertFalse(ctx.exception.dispatched)
                self.assertEqual(ctx.exception.code, f"upload_status_{status}")

    def test_content_rejection_codes_still_return_rejected(self):
        envelope = self.submission._prepare_production_request()
        raw_xml = base64.b64decode(envelope.with_context(bin_size=False).content)
        for status in ("7", "8"):
            with self.subTest(status=status):
                transport = ProductionSiiTransport()
                with patch.object(
                    transport,
                    "authentication_factory",
                    return_value=self._fake_auth(self._receipt(status)),
                ):
                    result = transport.send_envelope(
                        self.company, "production", raw_xml, "key-2"
                    )
                self.assertEqual(result["state"], "rejected")
                self.assertEqual(result["transport_code"], status)

    @staticmethod
    def _fake_auth(reply):
        class _Auth:
            def token(self, _company):
                return "TOKEN"

            def post(self, *args, **kwargs):
                return reply

            def invalidate_token(self, _company):
                pass

            def close(self):
                pass

        return _Auth()


@tagged("post_install", "-at_install")
class TestCertificationNonContentUploadStatus(CertificationRequestCase):
    """Certification uploads keep non-content STATUS codes retryable too."""

    def test_non_content_status_keeps_submission_in_error_and_dte_unknown(self):
        document, submission, _caf = self.issue()
        for count, status in enumerate(("1", "2", "3", "6", "99"), 1):
            with self.subTest(status=status):
                if submission.state == "error":
                    submission._write_internal({"state": "pending"})
                with fake_sii(FakeSiiSession(upload=upload_response(status=status))):
                    submission._job_send_to_sii()
                submission.invalidate_recordset()
                self.assertEqual(submission.state, "error")
                self.assertEqual(document.fiscal_state, "unknown")
                attempts = submission.attempt_ids.sorted("id")
                self.assertEqual(len(attempts), count)
                self.assertEqual(attempts[-1].state, "failed")
                self.assertEqual(attempts[-1].error_code, f"upload_status_{status}")
