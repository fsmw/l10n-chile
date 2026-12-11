# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import hashlib
from contextlib import contextmanager
from unittest.mock import Mock, patch

import psycopg2

from odoo import modules
from odoo.service.model import MAX_TRIES_ON_CONCURRENCY_FAILURE
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_signing.tests.common import SigningTestCase

from .common_production_request import ProductionRequestCase

PROD_LOGGER = "odoo.addons.l10n_cl_dte_gateway.models.production_submission"
ENV_LOGGER = "odoo.addons.l10n_cl_dte_gateway.models.envelope_submission"


@contextmanager
def _savepoint_cursors(env, events):
    """Run independent cursors as savepoints that record begin/commit/rollback."""
    cr = env.cr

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
            type(env.registry), "cursor", lambda registry, **kw: transaction()
        ),
    ):
        yield


def _expect_conflict(test_case, call):
    try:
        call()
    except psycopg2.errors.SerializationFailure:
        return
    test_case.fail("SerializationFailure was not raised")


@tagged("post_install", "-at_install")
class TestDocumentChannelOutcomeRetry(ProductionRequestCase):
    """Document-channel uploads (e.g. REST boleta) retry outcome recording."""

    def _run_document_conflict(self, conflicts, before_retry=None):
        uploads = []

        def send_document(*args, **kwargs):
            uploads.append(args[2])
            return {
                "state": "submitted",
                "track_id": "456",
                "raw_response": b'{"trackid": 456, "estado": "REC"}',
            }

        gateway = Mock(send_document=send_document)
        model = type(self.submission)
        original = model._create_response_artifact
        calls = []

        def create_artifact(record, *args, **kwargs):
            calls.append(record.id)
            artifact = original(record, *args, **kwargs)
            if len(calls) <= conflicts:
                raise psycopg2.errors.SerializationFailure("conflict")
            return artifact

        sleeps = []

        def sleep(delay):
            sleeps.append(delay)
            if before_retry and len(sleeps) == 1:
                before_retry()

        events = []
        return uploads, calls, sleeps, events, gateway, create_artifact, sleep

    def test_transient_conflict_records_document_receipt_without_resending(self):
        uploads, calls, sleeps, events, gateway, create_artifact, sleep = (
            self._run_document_conflict(conflicts=1)
        )
        model = type(self.submission)
        with (
            _savepoint_cursors(self.env, events),
            patch.object(model, "_uses_envelope_upload", return_value=False),
            patch.object(model, "_gateway", return_value=gateway),
            patch.object(model, "_create_response_artifact", create_artifact),
            patch(
                "odoo.addons.l10n_cl_dte_gateway.models.production_submission.time.sleep",
                sleep,
            ),
        ):
            self.submission._job_send_to_sii()

        self.submission.invalidate_recordset()
        self.assertEqual(len(uploads), 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(
            events,
            ["begin", "commit", "begin", "rollback", "begin", "commit"],
        )
        self.assertEqual(self.submission.state, "submitted")
        self.assertEqual(self.submission.track_id, "456")
        self.assertEqual(self.submission.document_id.fiscal_state, "submitted")

    def test_lasting_conflict_logs_document_track_id_and_never_resends(self):
        uploads, calls, sleeps, events, gateway, create_artifact, sleep = (
            self._run_document_conflict(conflicts=MAX_TRIES_ON_CONCURRENCY_FAILURE + 1)
        )
        model = type(self.submission)
        with (
            _savepoint_cursors(self.env, events),
            patch.object(model, "_uses_envelope_upload", return_value=False),
            patch.object(model, "_gateway", return_value=gateway),
            patch.object(model, "_create_response_artifact", create_artifact),
            patch(
                "odoo.addons.l10n_cl_dte_gateway.models.production_submission.time.sleep",
                sleep,
            ),
            self.assertLogs(PROD_LOGGER, level="ERROR") as logs,
        ):
            _expect_conflict(self, self.submission._job_send_to_sii)

        self.submission.invalidate_recordset()
        self.assertEqual(len(uploads), 1)
        self.assertEqual(len(calls), 1 + MAX_TRIES_ON_CONCURRENCY_FAILURE)
        self.assertEqual(len(sleeps), MAX_TRIES_ON_CONCURRENCY_FAILURE)
        self.assertEqual(self.submission.state, "sending")
        self.assertTrue(any("TrackID 456" in msg for msg in logs.output))

    def test_settled_document_send_stops_retrying(self):
        def settle():
            self.submission._write_internal({"state": "outcome_unknown"})

        uploads, calls, sleeps, events, gateway, create_artifact, sleep = (
            self._run_document_conflict(conflicts=1, before_retry=settle)
        )
        model = type(self.submission)
        with (
            _savepoint_cursors(self.env, events),
            patch.object(model, "_uses_envelope_upload", return_value=False),
            patch.object(model, "_gateway", return_value=gateway),
            patch.object(model, "_create_response_artifact", create_artifact),
            patch(
                "odoo.addons.l10n_cl_dte_gateway.models.production_submission.time.sleep",
                sleep,
            ),
            self.assertLogs(PROD_LOGGER, level="ERROR") as logs,
        ):
            self.submission._job_send_to_sii()

        self.submission.invalidate_recordset()
        self.assertEqual(len(uploads), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(self.submission.state, "outcome_unknown")
        self.assertTrue(
            any(
                "TrackID 456" in msg and "already settled" in msg for msg in logs.output
            )
        )


@tagged("post_install", "-at_install")
class TestEnvelopeSubmissionOutcomeRetry(SigningTestCase):
    """Multi-DTE envelope submissions retry outcome recording without resending."""

    def setUp(self):
        super().setUp()
        self.company = self.company.with_user(self.dte_manager)
        self.company.sudo().write({"dte_sii_environment": "certification"})
        self.company.partner_id.sudo().write({"vat": "12345678-5"})
        envelope = b"<EnvioDTE><SetDTE/></EnvioDTE>"
        self.envelope_sub = (
            self.env["l10n_cl.sii.envelope.submission"]
            .with_user(self.dte_manager)
            ._create_from_workflow(
                {
                    "name": "Synthetic envelope retry test",
                    "company_id": self.company.id,
                    "environment": "certification",
                    "request_xml": base64.b64encode(envelope),
                    "request_filename": "synthetic-envelope.xml",
                    "request_digest": hashlib.sha256(envelope).hexdigest(),
                    "idempotency_key": "synthetic-envelope-outcome-retry",
                }
            )
        )

    def _run_envelope_conflict(self, conflicts, before_retry=None):
        uploads = []

        def send_envelope(*args, **kwargs):
            uploads.append(args[2])
            return {
                "state": "submitted",
                "track_id": "9001",
                "transport_code": "0",
                "raw_response": (
                    b"<RECEPCIONDTE><STATUS>0</STATUS>"
                    b"<TRACKID>9001</TRACKID></RECEPCIONDTE>"
                ),
            }

        gateway = Mock(send_envelope=send_envelope)
        attempt_model = self.env["l10n_cl.sii.envelope.attempt"].__class__
        original = attempt_model._complete
        calls = []

        def complete(record, *args, **kwargs):
            calls.append(record.id)
            result = original(record, *args, **kwargs)
            if len(calls) <= conflicts:
                raise psycopg2.errors.SerializationFailure("conflict")
            return result

        sleeps = []

        def sleep(delay):
            sleeps.append(delay)
            if before_retry and len(sleeps) == 1:
                before_retry()

        events = []
        return uploads, calls, sleeps, events, gateway, complete, sleep

    def test_transient_conflict_records_envelope_receipt_without_resending(self):
        uploads, calls, sleeps, events, gateway, complete, sleep = (
            self._run_envelope_conflict(conflicts=1)
        )
        sub_model = type(self.envelope_sub)
        attempt_model = self.env["l10n_cl.sii.envelope.attempt"].__class__
        with (
            _savepoint_cursors(self.env, events),
            patch.object(sub_model, "_envelope_gateway", return_value=gateway),
            patch.object(attempt_model, "_complete", complete),
            patch(
                "odoo.addons.l10n_cl_dte_gateway.models.envelope_submission.time.sleep",
                sleep,
            ),
        ):
            self.envelope_sub._job_send()

        self.envelope_sub.invalidate_recordset()
        self.assertEqual(len(uploads), 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(
            events,
            ["begin", "commit", "begin", "rollback", "begin", "commit"],
        )
        self.assertEqual(self.envelope_sub.state, "submitted")
        self.assertEqual(self.envelope_sub.track_id, "9001")

    def test_lasting_conflict_logs_envelope_track_id_and_never_resends(self):
        uploads, calls, sleeps, events, gateway, complete, sleep = (
            self._run_envelope_conflict(conflicts=MAX_TRIES_ON_CONCURRENCY_FAILURE + 1)
        )
        sub_model = type(self.envelope_sub)
        attempt_model = self.env["l10n_cl.sii.envelope.attempt"].__class__
        with (
            _savepoint_cursors(self.env, events),
            patch.object(sub_model, "_envelope_gateway", return_value=gateway),
            patch.object(attempt_model, "_complete", complete),
            patch(
                "odoo.addons.l10n_cl_dte_gateway.models.envelope_submission.time.sleep",
                sleep,
            ),
            self.assertLogs(ENV_LOGGER, level="ERROR") as logs,
        ):
            _expect_conflict(self, self.envelope_sub._job_send)

        self.envelope_sub.invalidate_recordset()
        self.assertEqual(len(uploads), 1)
        self.assertEqual(len(calls), 1 + MAX_TRIES_ON_CONCURRENCY_FAILURE)
        self.assertEqual(len(sleeps), MAX_TRIES_ON_CONCURRENCY_FAILURE)
        self.assertEqual(self.envelope_sub.state, "sending")
        self.assertTrue(any("TrackID 9001" in msg for msg in logs.output))

    def test_settled_envelope_send_stops_retrying(self):
        def settle():
            self.envelope_sub._write_internal({"state": "outcome_unknown"})

        uploads, calls, sleeps, events, gateway, complete, sleep = (
            self._run_envelope_conflict(conflicts=1, before_retry=settle)
        )
        sub_model = type(self.envelope_sub)
        attempt_model = self.env["l10n_cl.sii.envelope.attempt"].__class__
        with (
            _savepoint_cursors(self.env, events),
            patch.object(sub_model, "_envelope_gateway", return_value=gateway),
            patch.object(attempt_model, "_complete", complete),
            patch(
                "odoo.addons.l10n_cl_dte_gateway.models.envelope_submission.time.sleep",
                sleep,
            ),
            self.assertLogs(ENV_LOGGER, level="ERROR") as logs,
        ):
            self.envelope_sub._job_send()

        self.envelope_sub.invalidate_recordset()
        self.assertEqual(len(uploads), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(self.envelope_sub.state, "outcome_unknown")
        self.assertTrue(
            any(
                "TrackID 9001" in msg and "already settled" in msg
                for msg in logs.output
            )
        )
