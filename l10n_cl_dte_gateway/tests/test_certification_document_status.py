# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

"""Reconcile uploads whose SII answer was lost, through QueryEstDte."""

import base64
import re
from datetime import timedelta
from http.client import RemoteDisconnected
from unittest.mock import Mock, patch

import requests
from lxml import etree
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged

from ..services.certification_document_transport import CertificationDocumentTransport
from ..services.document_status import (
    DOCUMENT_INCONCLUSIVE,
    DOCUMENT_NOT_RECEIVED,
    DOCUMENT_RECEIVED,
    NOT_RECEIVED_MIN_AGE,
    RECONCILE_NOT_RECEIVED,
    RECONCILE_RECEIVED,
    RECONCILE_TOO_RECENT,
    parse_document_status,
)
from ..services.production_transport import ProductionSiiTransport
from .common_certification_request import (
    SYNTHETIC_VAT,
    FakeSiiSession,
    document_status_response,
    fake_sii,
)
from .test_certification_submission_job import CertificationRequestCase
from .test_certification_transport import upload_response

SII = "{http://www.sii.cl/SiiDte}"
QUERY_PARAMETERS = [
    "RutConsultante",
    "DvConsultante",
    "RutCompania",
    "DvCompania",
    "RutReceptor",
    "DvReceptor",
    "TipoDte",
    "FolioDte",
    "FechaEmisionDte",
    "MontoDte",
    "Token",
]
SYNTHETIC_DTE = (
    b'<DTE xmlns="http://www.sii.cl/SiiDte" version="1.0"><Documento ID="F7T61">'
    b"<Encabezado><IdDoc><TipoDTE>61</TipoDTE><Folio>7</Folio>"
    b"<FchEmis>2026-12-07</FchEmis></IdDoc>"
    b"<Emisor><RUTEmisor>76086428-5</RUTEmisor></Emisor>"
    b"<Receptor><RUTRecep>66666666-6</RUTRecep></Receptor>"
    b"<Totales><MntTotal>6780</MntTotal></Totales></Encabezado>"
    b"</Documento></DTE>"
)


def lost_answer():
    """SII closed the connection after the upload body: it may hold the DTE."""
    return requests.ConnectionError(
        ProtocolError("Connection aborted.", RemoteDisconnected("synthetic"))
    )


def query_values(body):
    call = etree.fromstring(body).find(".//{http://DefaultNamespace}getEstDte")
    return [(etree.QName(node).localname, node.text) for node in call]


class TestDocumentStatusReplies(TransactionCase):
    def test_only_fau_error_3_proves_the_dte_was_not_received(self):
        for state, error, expected in (
            ("FAU", "3", DOCUMENT_NOT_RECEIVED),
            ("FAU", "2", DOCUMENT_INCONCLUSIVE),
            ("DOK", "0", DOCUMENT_RECEIVED),
            ("DNK", "0", DOCUMENT_RECEIVED),
            ("FAN", "0", DOCUMENT_INCONCLUSIVE),
            ("EMP", "-3", DOCUMENT_INCONCLUSIVE),
        ):
            with self.subTest(state=state, error=error):
                reply = document_status_response(state, error)
                result = parse_document_status(reply)
                self.assertEqual(result["state"], expected)
                self.assertEqual(result["transport_code"], state)
                self.assertEqual(result["error_code"], error)
                self.assertEqual(result["raw_response"], reply)

    def test_production_query_retries_a_rejected_token_once(self):
        auth = Mock()
        auth.token.side_effect = ["expired", "fresh"]
        auth.soap.side_effect = [
            document_status_response("001", "0"),
            document_status_response(),
        ]
        transport = ProductionSiiTransport(authentication_factory=lambda: auth)
        company = Mock(vat="76086428-5", dte_sii_sender_vat="12345678-5")
        with patch.object(transport, "validate_configuration", return_value=True):
            result = transport.query_document(company, "production", SYNTHETIC_DTE)
        self.assertEqual(result["state"], DOCUMENT_NOT_RECEIVED)
        auth.invalidate_token.assert_called_once_with(company)
        auth.close.assert_called_once()
        calls = auth.soap.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[:2], ("QueryEstDte", "getEstDte"))
        self.assertEqual(list(calls[1].args[2]), QUERY_PARAMETERS)
        self.assertEqual(
            list(calls[1].args[2].values()),
            [
                "12345678",
                "5",
                "76086428",
                "5",
                "66666666",
                "6",
                "61",
                "7",
                "07122026",
                "6780",
                "fresh",
            ],
        )

    def test_query_refuses_a_dte_from_another_issuer(self):
        auth = Mock()
        transport = ProductionSiiTransport(authentication_factory=lambda: auth)
        company = Mock(vat="12345678-5", dte_sii_sender_vat="12345678-5")
        with (
            patch.object(transport, "validate_configuration", return_value=True),
            self.assertRaises(ValidationError),
        ):
            transport.query_document(company, "production", SYNTHETIC_DTE)
        auth.soap.assert_not_called()


@tagged("post_install", "-at_install")
class TestCertificationDocumentStatus(CertificationRequestCase):
    """A lost upload answer is resolved by asking SII for the DTE itself."""

    def lose_upload(self, folio=100):
        document, submission, _caf = self.issue(folio=folio)
        with fake_sii(FakeSiiSession(upload=lost_answer())) as session:
            submission._job_send_to_sii()
        self.assertEqual(submission.state, "outcome_unknown", submission.sii_message)
        self.assertEqual(session.upload_count(), 1)
        return document, submission, session

    def age(self, attempts, delta=NOT_RECEIVED_MIN_AGE + timedelta(minutes=1)):
        attempts.flush_recordset()
        self.env.cr.execute(
            "UPDATE l10n_cl_submission_attempt SET started_at = started_at - %s, "
            "completed_at = completed_at - %s WHERE id = ANY(%s)",
            [delta, delta, attempts.ids],
        )
        attempts.invalidate_recordset()

    def reconcile(self, submission, *answers):
        with fake_sii(FakeSiiSession(document_statuses=answers)) as session:
            submission.with_context(
                queue_job__no_delay=True
            ).action_enqueue_reconciliation()
        self.assertEqual(session.upload_count(), 0)
        return session

    def resend(self, submission, upload=None):
        with fake_sii(FakeSiiSession(upload=upload)) as session:
            submission.with_context(
                queue_job__no_delay=True
            ).action_enqueue_submission()
        return session

    @staticmethod
    def reconciles(submission):
        return submission.attempt_ids.filtered(
            lambda item: item.operation == "reconcile"
        )

    def test_query_carries_the_identity_of_the_signed_dte(self):
        document, _submission, _caf = self.issue()
        signed = base64.b64decode(document._get_signed_artifact().content)
        session = FakeSiiSession(document_statuses=[document_status_response()])
        with fake_sii(session):
            result = CertificationDocumentTransport().query_document(
                self.company, "certification", signed
            )
        self.assertEqual(result["state"], DOCUMENT_NOT_RECEIVED)
        self.assertEqual(session.upload_count(), 0)
        self.assertTrue(
            session.urls[-1].startswith("https://maullin.sii.cl/DTEWS/QueryEstDte")
        )
        values = query_values(session.document_queries[0])
        self.assertEqual([name for name, _value in values], QUERY_PARAMETERS)
        values = dict(values)
        header = etree.fromstring(signed).find(f"{SII}Documento/{SII}Encabezado")
        issued = header.findtext(f"{SII}IdDoc/{SII}FchEmis")
        receiver = header.findtext(f"{SII}Receptor/{SII}RUTRecep").split("-")
        number, dv = SYNTHETIC_VAT.split("-")
        self.assertEqual(
            values,
            {
                "RutConsultante": number,
                "DvConsultante": dv,
                "RutCompania": number,
                "DvCompania": dv,
                "RutReceptor": receiver[0].lstrip("0"),
                "DvReceptor": receiver[1].upper(),
                "TipoDte": "33",
                "FolioDte": "100",
                "FechaEmisionDte": "".join(reversed(issued.split("-"))),
                "MontoDte": header.findtext(f"{SII}Totales/{SII}MntTotal"),
                "Token": "synthetic42",
            },
        )
        self.assertTrue(re.fullmatch(r"\d{8}", values["FechaEmisionDte"]))

    def test_upload_proven_unreceived_is_resent_once_with_the_same_envelope(self):
        document, submission, lost = self.lose_upload()
        first = self.sends(submission)
        envelope = submission.transport_request_artifact_id
        self.age(first)
        query = self.reconcile(submission, document_status_response())
        self.assertEqual(len(query.document_queries), 1)
        self.assertEqual(submission.state, "error", submission.sii_message)
        self.assertEqual(document.fiscal_state, "outcome_unknown")
        self.assertEqual(first.state, "unknown")
        proof = self.reconciles(submission)
        self.assertEqual(proof.state, "completed")
        self.assertEqual(proof.error_code, RECONCILE_NOT_RECEIVED)
        evidence = document.artifact_ids.filtered(
            lambda item: item.sha256 == proof.response_digest
        )
        self.assertEqual(evidence.role, "status_response")
        self.assertTrue(submission._was_never_dispatched())
        resent = self.resend(submission)
        # A repeated action after the receipt neither resends nor rebuilds.
        repeated = self.resend(submission)
        self.assertEqual(lost.upload_count() + resent.upload_count(), 2)
        self.assertEqual(repeated.upload_count(), 0)
        self.assertEqual(resent.uploads, [base64.b64decode(envelope.content)])
        self.assertEqual(submission.transport_request_artifact_id, envelope)
        self.assertEqual(submission.state, "submitted", submission.sii_message)
        self.assertEqual(submission.track_id, "123")
        self.assertEqual(document.fiscal_state, "submitted")
        self.assertEqual(len(self.sends(submission)), 2)
        self.assertEqual(first.state, "unknown")
        self.assertEqual((self.sends(submission) - first).state, "completed")

    def test_resend_rejected_by_sii_is_a_verified_rejection(self):
        document, submission, _lost = self.lose_upload()
        self.age(self.sends(submission))
        self.reconcile(submission, document_status_response())
        self.resend(submission, upload=upload_response(status="7"))
        self.assertEqual(submission.state, "rejected", submission.sii_message)
        self.assertEqual(document.fiscal_state, "rejected")
        self.assertIn("Invalid schema", submission.sii_message)

    def test_dte_held_by_sii_keeps_resend_blocked(self):
        for folio, state in ((100, "DOK"), (110, "DNK")):
            with self.subTest(state=state):
                document, submission, _lost = self.lose_upload(folio)
                self.age(self.sends(submission))
                self.reconcile(submission, document_status_response(state, "0"))
                self.assertEqual(submission.state, "outcome_unknown")
                self.assertEqual(document.fiscal_state, "outcome_unknown")
                self.assertEqual(self.reconciles(submission).state, "completed")
                self.assertEqual(
                    self.reconciles(submission).error_code, RECONCILE_RECEIVED
                )
                self.assertFalse(submission._was_never_dispatched())
                self.assertEqual(self.resend(submission).upload_count(), 0)
                self.assertEqual(submission.state, "outcome_unknown")
                self.assertEqual(self.sends(submission).state, "unknown")

    def test_recent_upload_is_not_proven_absent(self):
        document, submission, _lost = self.lose_upload()
        self.age(self.sends(submission), NOT_RECEIVED_MIN_AGE - timedelta(minutes=5))
        self.reconcile(submission, document_status_response())
        self.assertEqual(submission.state, "outcome_unknown")
        self.assertEqual(document.fiscal_state, "outcome_unknown")
        self.assertEqual(self.reconciles(submission).state, "unknown")
        self.assertEqual(self.reconciles(submission).error_code, RECONCILE_TOO_RECENT)
        self.assertFalse(submission._was_never_dispatched())
        self.assertEqual(self.resend(submission).upload_count(), 0)

    def test_unavailable_or_unclear_lookup_changes_nothing(self):
        for folio, answer in (
            (100, 503),
            (110, document_status_response("FAU", "2")),
            (120, document_status_response("EMP", "-3")),
        ):
            with self.subTest(answer=answer):
                _document, submission, _lost = self.lose_upload(folio)
                self.age(self.sends(submission))
                self.reconcile(submission, answer)
                self.assertEqual(submission.state, "outcome_unknown")
                self.assertNotEqual(
                    self.reconciles(submission).error_code, RECONCILE_NOT_RECEIVED
                )
                self.assertFalse(submission._was_never_dispatched())
                self.assertEqual(self.resend(submission).upload_count(), 0)

    def test_upload_that_never_connected_is_retryable(self):
        refused = NewConnectionError(None, "synthetic")
        refused.__cause__ = ConnectionRefusedError(111, "synthetic")
        never_sent = requests.ConnectionError(MaxRetryError(None, "/", reason=refused))
        document, submission, _caf = self.issue()
        with fake_sii(FakeSiiSession(upload=never_sent)):
            submission._job_send_to_sii()
        self.assertEqual(submission.state, "error", submission.sii_message)
        self.assertEqual(document.fiscal_state, "unknown")
        self.assertEqual(self.sends(submission).state, "failed")
        self.assertIn("NewConnectionError", submission.sii_message)
        self.assertTrue(submission._was_never_dispatched())
        self.assertEqual(self.resend(submission).upload_count(), 1)
        self.assertEqual(submission.state, "submitted", submission.sii_message)
