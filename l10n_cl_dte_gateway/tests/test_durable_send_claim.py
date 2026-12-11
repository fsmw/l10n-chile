# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from contextlib import contextmanager
from unittest.mock import patch

import psycopg2
from lxml import etree

from odoo import modules
from odoo.service.model import MAX_TRIES_ON_CONCURRENCY_FAILURE
from odoo.tests import tagged

from ..services.certification_auth import SiiTransportError
from ..services.certification_document_transport import CertificationDocumentTransport
from ..services.production_response_parser import parse_upload
from ..services.production_transport import ProductionSiiTransport
from .common_production_request import ProductionRequestCase
from .test_certification_submission_job import CertificationRequestCase

SII = "{http://www.sii.cl/SiiDte}"
SEND_LOGGER = "odoo.addons.l10n_cl_dte_gateway.models.production_submission"


class WorkerLost(BaseException):
    """The worker died after the upload: no handler runs, its transaction is lost."""


class DurableSendClaimMixin:
    """SII may have received an envelope whose local transaction was lost."""

    transport = None
    # Odoo collects only methods defined on the concrete class otherwise.
    allow_inherited_tests_method = True

    def _upload(self, side_effect):
        return patch.object(self.transport, "send_envelope", side_effect=side_effect)

    def _sends(self):
        return self.submission.attempt_ids.filtered(
            lambda attempt: attempt.operation == "send"
        )

    def _lose_transaction_after_upload(self):
        uploads = []

        def upload(*args, **kwargs):
            uploads.append(args[2])
            raise WorkerLost

        with self._upload(upload):
            self._expect_loss(WorkerLost)
        self.submission.invalidate_recordset()
        return uploads

    def _expect_loss(self, error_class):
        # Odoo's assertRaises rolls back a savepoint, which would also undo the
        # committed claim this test must observe.
        try:
            self.submission._job_send_to_sii()
        except error_class:
            return
        self.fail(f"{error_class.__name__} was not raised")

    def _age_send_claim(self):
        self.env.cr.execute(
            "UPDATE l10n_cl_submission_attempt "
            "SET started_at = started_at - interval '31 minutes' WHERE id = ANY(%s)",
            [self._sends().ids],
        )
        self.env.invalidate_all()

    @contextmanager
    def _recorded_transactions(self, events):
        """Run independent transactions as savepoints that log their fate."""
        cr = self.env.cr

        @contextmanager
        def transaction():
            events.append("begin")
            try:
                with cr.savepoint():
                    yield cr
            except BaseException:
                events.append("rollback")
                raise
            events.append("commit")

        with (
            patch.object(modules.module, "current_test", False),
            patch.object(
                type(self.env.registry), "cursor", lambda registry, **kw: transaction()
            ),
        ):
            yield

    def _receipt(self, request):
        """An SII upload receipt with TrackID 123 for the uploaded envelope."""
        header = etree.fromstring(request).find(f"{SII}SetDTE/{SII}Caratula")
        issuer = header.findtext(SII + "RutEmisor")
        sender = header.findtext(SII + "RutEnvia")
        raw = (
            f"<RECEPCIONDTE><RUTSENDER>{sender}</RUTSENDER>"
            f"<RUTCOMPANY>{issuer}</RUTCOMPANY>"
            "<STATUS>0</STATUS><TRACKID>123</TRACKID></RECEPCIONDTE>"
        ).encode()
        return parse_upload(raw, issuer, sender)

    def _conflicting_outcome(self, conflicts, before_retry=None):
        """Apply the real outcome, then lose its transaction to a conflict."""
        model = type(self.submission)
        original = model._apply_production_outcome
        calls = []

        def apply(record, *args, **kwargs):
            calls.append(record.id)
            result = original(record, *args, **kwargs)
            if len(calls) <= conflicts:
                raise psycopg2.errors.SerializationFailure("conflict")
            return result

        return (
            patch.object(model, "_apply_production_outcome", apply),
            patch("time.sleep", side_effect=before_retry),
            calls,
        )

    def _run_job(self):
        # A database error escaping the job means the outcome was lost.
        try:
            self.submission._job_send_to_sii()
        except psycopg2.Error as error:
            self.fail(f"The SII outcome was lost: {error!r}")
        self.env.invalidate_all()

    def _responses(self):
        return self.submission.document_id.sudo().artifact_ids.filtered(
            lambda artifact: artifact.role == "sii_response"
        )

    def test_claim_is_committed_before_the_upload(self):
        events = []

        def upload(*args, **kwargs):
            events.append("upload")
            raise SiiTransportError("Timeout", dispatched=True, code="timeout")

        with self._recorded_transactions(events), self._upload(upload):
            self.submission._job_send_to_sii()
        self.assertEqual(events, ["begin", "commit", "begin", "upload", "commit"])
        self.assertEqual(self.submission.state, "outcome_unknown")

    def test_conflict_after_upload_records_the_receipt_in_a_new_transaction(self):
        events = []

        def upload(*args, **kwargs):
            events.append("upload")
            return self._receipt(args[2])

        conflict, backoff, calls = self._conflicting_outcome(1)
        with (
            self._recorded_transactions(events),
            self._upload(upload) as sent,
            conflict,
            backoff,
        ):
            self._run_job()
        self.assertEqual(
            events,
            ["begin", "commit", "begin", "upload", "rollback", "begin", "commit"],
        )
        self.assertEqual(sent.call_count, 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.submission.state, "submitted")
        self.assertEqual(self.submission.track_id, "123")
        self.assertEqual(self.submission.document_id.fiscal_state, "submitted")
        self.assertEqual(self._sends().state, "completed")
        self.assertEqual(len(self._responses()), 1)

    def test_conflict_after_an_unknown_upload_keeps_it_unknown(self):
        lost = SiiTransportError("Timeout", dispatched=True, code="timeout")
        conflict, backoff, calls = self._conflicting_outcome(1)
        with self._upload(lost) as sent, conflict, backoff:
            self._run_job()
        self.assertEqual(sent.call_count, 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.submission.state, "outcome_unknown")
        self.assertEqual(self._sends().state, "unknown")
        self.assertIn("Timeout", self.submission.sii_message)

    def test_outcome_retry_respects_a_recovered_claim(self):
        def recover(_delay):
            # The stale-claim cron resolves the send before the retry runs.
            self.submission._recover_interrupted_send(self._sends())

        conflict, backoff, calls = self._conflicting_outcome(1, before_retry=recover)
        with (
            self._upload(lambda *args, **kw: self._receipt(args[2])) as sent,
            conflict,
            backoff,
            self.assertLogs(SEND_LOGGER, "ERROR") as logs,
        ):
            self._run_job()
        self.assertIn("TrackID 123", logs.output[0])
        self.assertIn("already settled", logs.output[0])
        self.assertEqual(sent.call_count, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.submission.state, "outcome_unknown")
        self.assertEqual(self._sends().error_code, "interrupted_send")
        self.assertFalse(self.submission.track_id)

    def test_other_database_errors_after_upload_are_not_retried(self):
        with (
            self._upload(lambda *args, **kw: self._receipt(args[2])) as sent,
            patch.object(
                type(self.submission),
                "_apply_production_outcome",
                side_effect=psycopg2.errors.UniqueViolation("duplicate"),
            ) as apply,
        ):
            self._expect_loss(psycopg2.errors.UniqueViolation)
        self.assertEqual(sent.call_count, 1)
        self.assertEqual(apply.call_count, 1)
        self.submission.invalidate_recordset()
        self.assertEqual(self.submission.state, "sending")

    def test_lost_transaction_after_upload_never_resends(self):
        uploads = self._lose_transaction_after_upload()
        self.assertEqual(len(uploads), 1)
        # The committed claim survives: bound envelope, started attempt.
        self.assertEqual(self.submission.state, "sending")
        self.assertEqual(self._sends().state, "started")
        envelope = self.submission.transport_request_artifact_id
        self.assertEqual(self._sends().request_digest, envelope.sha256)

        with self._upload(AssertionError("second upload")) as again:
            self.submission._job_send_to_sii()
            self.submission.with_context(
                queue_job__no_delay=True
            ).action_enqueue_submission()
            self._age_send_claim()
            self.env["l10n_cl.electronic.submission"]._cron_recover_interrupted_sends()
            self.assertEqual(self.submission.state, "outcome_unknown")
            self.submission.with_context(
                queue_job__no_delay=True
            ).action_enqueue_submission()
        again.assert_not_called()
        self.assertEqual(self._sends().state, "unknown")
        self.assertEqual(self._sends().error_code, "interrupted_send")
        self.assertEqual(self.submission.document_id.fiscal_state, "outcome_unknown")
        self.assertFalse(self.submission._was_never_dispatched())
        self.assertIn("SII portal", self.submission.sii_message)

    def test_lasting_conflict_after_upload_never_resends(self):
        lost = SiiTransportError("Timeout", dispatched=True, code="timeout")
        with (
            self._upload(lost) as upload,
            patch.object(
                type(self.submission),
                "_apply_production_outcome",
                side_effect=psycopg2.errors.SerializationFailure("conflict"),
            ) as apply,
            patch("time.sleep") as backoff,
            self.assertLogs(SEND_LOGGER, "ERROR") as logs,
        ):
            self._expect_loss(psycopg2.errors.SerializationFailure)
            self.submission.invalidate_recordset()
            # The worker retries the whole job after a serialization failure.
            self.submission._job_send_to_sii()
        self.assertEqual(upload.call_count, 1)
        self.assertIn("TrackID unknown", logs.output[0])
        # The upload transaction plus every bounded retry of its outcome.
        self.assertEqual(apply.call_count, 1 + MAX_TRIES_ON_CONCURRENCY_FAILURE)
        self.assertEqual(backoff.call_count, MAX_TRIES_ON_CONCURRENCY_FAILURE)
        self.assertEqual(self.submission.state, "sending")

    def test_recent_claim_is_left_to_its_worker(self):
        self._lose_transaction_after_upload()
        self.env["l10n_cl.electronic.submission"]._cron_recover_interrupted_sends()
        self.assertEqual(self.submission.state, "sending")
        self.assertEqual(self._sends().state, "started")


@tagged("post_install", "-at_install")
class TestProductionDurableSendClaim(DurableSendClaimMixin, ProductionRequestCase):
    transport = ProductionSiiTransport

    def setUp(self):
        super().setUp()
        self.submission = self.submission.sudo()


@tagged("post_install", "-at_install")
class TestCertificationDurableSendClaim(
    DurableSendClaimMixin, CertificationRequestCase
):
    transport = CertificationDocumentTransport

    def setUp(self):
        super().setUp()
        _document, self.submission, _caf = self.issue()
