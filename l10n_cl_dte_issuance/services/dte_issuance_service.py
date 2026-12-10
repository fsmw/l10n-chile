# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import json

from odoo import _
from odoo.exceptions import AccessError, UserError

REISSUE_SUFFIX = ":reissue-"


def _like_literal(value):
    """Escape a value for use as a literal prefix in an SQL LIKE pattern."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class DteIssuanceService:
    """Orchestrate durable DTE issuance independently of XML format."""

    def _protected_document_fields(self, env):
        return env["l10n_cl.dte.source.registry"]._dte_protected_document_fields()

    def issue(self, source, adapter, document_code, reissue_rejected=False):
        """Keep fiscal preparation, evidence, folio and queue writes atomic.

        A DTE that SII rejected is resumed as it is (for review) unless the
        caller asks to ``reissue_rejected``: then a new DTE with a new folio
        replaces it and the rejected one stays as evidence.
        """
        source.ensure_one()
        self._check_issuance_access(source)
        self._check_source_access(source, document_code)
        source = source.sudo()
        with source.env.cr.savepoint():
            return self._issue(
                source, adapter, document_code, reissue_rejected=reissue_rejected
            )

    def prepare(self, source, adapter, document_code):
        """Sign a DTE and retain its evidence without dispatching it."""
        source.ensure_one()
        self._check_issuance_access(source)
        self._check_source_access(source, document_code)
        source = source.sudo()
        with source.env.cr.savepoint():
            return self._prepare(source, adapter, document_code)

    def _check_issuance_access(self, source):
        if not source.env.user.has_group("l10n_cl_dte_core.group_dte_user"):
            raise AccessError(
                source.env._("Only a DTE user can issue electronic documents.")
            )

    def _check_source_access(self, source, document_code):
        """Authorize every call, including resume, before service-owned elevation."""
        source.check_access("read")
        check = getattr(source, "_check_dte_source_access", None)
        if check is not None:
            check(document_code)
        else:
            source.check_access("write")

    def _issue(self, source, adapter, document_code, reissue_rejected=False):
        document = self._prepare(
            source, adapter, document_code, reissue_rejected=reissue_rejected
        )
        return self._enqueue_prepared(source, adapter, document)

    def _find_existing(self, source, base_key, reissue_rejected):
        """Return ``(document to resume, key of a new document)``.

        The live DTE of the source is resumed. When every DTE of the source was
        rejected, the latest one is resumed, or, on request, a new key derived
        from it lets a new DTE replace it.
        """
        documents = source.env["l10n_cl.electronic.document"].search(
            [
                ("company_id", "=", source.company_id.id),
                "|",
                ("source_key", "=", base_key),
                ("source_key", "=like", _like_literal(base_key + REISSUE_SUFFIX) + "%"),
            ],
            order="id desc",
        )
        live = documents.filtered(lambda item: item.fiscal_state != "rejected")[:1]
        if live or not documents:
            return live, base_key
        if not reissue_rejected:
            return documents[:1], base_key
        return documents.browse(), f"{base_key}{REISSUE_SUFFIX}{documents[0].id}"

    def _prepare(self, source, adapter, document_code, reissue_rejected=False):
        source.ensure_one()
        document_model = source.env["l10n_cl.electronic.document"]
        company = source.company_id
        environment = company.dte_sii_environment
        base_key = adapter.source_key(source, document_code)
        document, source_key = self._find_existing(source, base_key, reissue_rejected)
        if document:
            return self._resume_prepared(document)

        adapter.validate_source(source, document_code)
        document, source_key = self._find_existing(source, base_key, reissue_rejected)
        if document:
            return self._resume_prepared(document)
        caf = adapter.select_caf(source, environment, document_code)
        source_values = adapter.document_source_values(source)
        extra_values = adapter.prepare_document_values(source, document_code)
        source.env["l10n_cl.dte.source.registry"]._check_adapter_values(
            source._name, source_values, extra_values
        )
        document = document_model.sudo().create(
            {
                "name": source.name or source.display_name,
                "company_id": company.id,
                "document_code": document_code,
                "sii_environment": environment,
                "source_key": source_key,
                **source_values,
                **extra_values,
            }
        )
        folio = caf.sudo().action_reserve_folio(document, f"{source_key}:folio")
        snapshot = adapter.capture_snapshot(source, caf, folio.number, document_code)
        snapshot_bytes = json.dumps(
            snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("UTF-8")
        snapshot_artifact = adapter.create_artifact(
            source,
            document,
            "source_snapshot",
            snapshot_bytes,
            adapter.snapshot_producer_version,
        )
        document.sudo().action_record_source_snapshot(snapshot_artifact.id)
        snapshot["ted_xml"] = adapter.compose_ted(snapshot, caf)
        unsigned_xml = adapter.compose_unsigned_document(snapshot)
        unsigned_artifact = adapter.create_artifact(
            source,
            document,
            "unsigned_xml",
            unsigned_xml,
            adapter.artifact_producer_version,
        )
        document.sudo().action_record_transition(
            "prepared", "dte_xml_prepared", artifact_id=unsigned_artifact.id
        )
        signed_xml = adapter.sign_document(
            company, document.sii_environment, unsigned_xml
        )
        adapter.validate_document(signed_xml)
        signed_artifact = adapter.create_artifact(
            source,
            document,
            "signed_xml",
            signed_xml,
            adapter.artifact_producer_version,
        )
        document.sudo().action_record_transition(
            "signed", "dte_xml_signed", artifact_id=signed_artifact.id
        )
        folio.sudo().action_consume()
        return document

    def _enqueue_prepared(self, source, adapter, document):
        # Serialize queueing with signature revision creation so the request
        # always captures the current signature and freezes it before dispatch.
        document.env.cr.execute(
            "SELECT id FROM l10n_cl_electronic_document WHERE id = %s FOR UPDATE",
            [document.id],
        )
        document.invalidate_recordset()
        if document.preparation_state == "queued":
            return self._resume_existing(source, document)
        if document.preparation_state != "signed":
            raise UserError(_("Only a signed DTE can be queued for submission."))
        signed_artifacts = document._get_signed_artifact()
        if len(signed_artifacts) != 1:
            raise UserError(_("A signed DTE needs one signed XML artifact."))
        signed_artifacts.action_verify_integrity()
        signed_xml = base64.b64decode(signed_artifacts.content, validate=True)
        request_artifact = adapter.create_artifact(
            source,
            document,
            "sii_request",
            signed_xml,
            adapter.artifact_producer_version,
        )
        document.sudo().action_record_transition(
            "queued", "dte_submission_queued", artifact_id=request_artifact.id
        )
        submission = (
            source.env["l10n_cl.electronic.submission"]
            .sudo()
            .create(
                {
                    "document_id": document.id,
                    "environment": document.sii_environment,
                    "demo_scenario": (
                        source.env.context.get("dte_demo_scenario", "accepted")
                        if document.sii_environment == "demo"
                        else "accepted"
                    ),
                    "idempotency_key": f"{document.source_key}:submission",
                }
            )
        )
        submission.action_enqueue_submission()
        return document

    def _resume_prepared(self, document):
        if document.preparation_state not in {"signed", "queued"}:
            raise UserError(_("The existing DTE is not ready to resume."))
        return document

    def _resume_existing(self, source, document):
        if document.preparation_state != "queued":
            raise UserError(
                _("A DTE already exists for this source and is not ready to resend.")
            )
        submission = (
            source.env["l10n_cl.electronic.submission"]
            .sudo()
            .search([("document_id", "=", document.id)], limit=1)
        )
        if not submission:
            raise UserError(_("The existing DTE has no submission record."))
        submission.action_enqueue_submission()
        return document
