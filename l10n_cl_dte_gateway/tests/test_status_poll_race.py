# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from odoo.tests import tagged

from .common_certification_request import FakeSiiSession, fake_sii
from .test_certification_submission_job import CertificationRequestCase


@tagged("post_install", "-at_install")
class TestStatusPollRace(CertificationRequestCase):
    """A stale status poll must not fail or clobber a settled submission."""

    def _submitted(self):
        document, submission, _caf = self.issue()
        with fake_sii(FakeSiiSession()):
            submission._job_send_to_sii()
        self.assertEqual(submission.state, "submitted")
        return document, submission

    def _settle(self, document, submission, final_state, message):
        artifact = self.create_artifact(document, "status_response", b"<settled/>")
        submission._write_internal({"state": final_state, "sii_message": message})
        document.sudo().action_record_transition(
            final_state,
            f"sii_status_{final_state}",
            message=message,
            artifact_id=artifact.id,
        )

    def _run_stale_poll(self, document, submission, final_state, message):
        gateway = submission._gateway()

        def stale_query(*args, **kwargs):
            self._settle(document, submission, final_state, message)
            return {
                "state": "processing",
                "transport_code": "SOK",
                "detail": "Stale processing answer",
                "raw_response": b"<stale/>",
                "is_simulated": False,
            }

        with (
            patch.object(type(submission), "_gateway", return_value=gateway),
            patch.object(gateway, "query_status", side_effect=stale_query),
        ):
            submission._job_query_sii_status()

    def test_stale_processing_poll_does_not_overwrite_accepted_submission(self):
        document, submission = self._submitted()
        message = "EPR Accepted by concurrent poll"

        self._run_stale_poll(document, submission, "accepted", message)

        submission.invalidate_recordset()
        self.assertEqual(submission.state, "accepted")
        self.assertEqual(document.fiscal_state, "accepted")
        self.assertEqual(submission.sii_message, message)
        query_attempt = submission.attempt_ids.filtered(
            lambda item: item.operation == "query"
        )
        self.assertEqual(query_attempt.state, "completed")

    def test_stale_processing_poll_does_not_overwrite_rejected_submission(self):
        document, submission = self._submitted()
        message = "RCH Rejected by concurrent poll"

        self._run_stale_poll(document, submission, "rejected", message)

        submission.invalidate_recordset()
        self.assertEqual(submission.state, "rejected")
        self.assertEqual(document.fiscal_state, "rejected")
        self.assertEqual(submission.sii_message, message)
        query_attempt = submission.attempt_ids.filtered(
            lambda item: item.operation == "query"
        )
        self.assertEqual(query_attempt.state, "completed")
