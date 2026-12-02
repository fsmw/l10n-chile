# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import base64
import hashlib
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from odoo import Command, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)

from ..services.boleta_envelope_composer import BoletaEnvelopeComposer
from ..services.certification_set import (
    BoletaSetTransport,
    CertificationBoletaAdapter,
    compose_consumption,
)


class Envelope(models.Model):
    _inherit = "l10n_cl.sii.envelope.submission"

    boleta_kind = fields.Selection(
        [
            ("set", "Boleta certification set"),
            ("consumption", "Certification folio consumption"),
        ],
        readonly=True,
    )
    boleta_move_ids = fields.Many2many(
        "account.move", readonly=True, check_company=True
    )

    def _envelope_gateway(self):
        if self.boleta_kind:
            return BoletaSetTransport(self.boleta_kind)
        return super()._envelope_gateway()

    def _check_document_counts(self, counts):
        if self.boleta_kind == "consumption" and not counts:
            return
        return super()._check_document_counts(counts)

    def _create_boleta_envelope(self, moves, kind, key, content):
        return self._create_from_workflow(
            {
                "name": key,
                "company_id": moves.company_id.id,
                "environment": "certification",
                "request_xml": base64.b64encode(content),
                "request_filename": kind + ".xml",
                "request_digest": hashlib.sha256(content).hexdigest(),
                "idempotency_key": key,
                "boleta_kind": kind,
                "boleta_move_ids": [Command.set(moves.ids)],
            }
        )

    def action_prepare_boleta_consumption(self):
        self.ensure_one()
        self._check_manager()
        if self.boleta_kind != "set" or self.state != "accepted":
            raise UserError(
                self.env._("An accepted certification boleta set is required.")
            )
        moves = self.boleta_move_ids
        key = f"RCOF-{self.company_id.id}-{moves[0].invoice_date}"
        previous = self.search([("idempotency_key", "=", key)], limit=1)
        if previous:
            if previous.boleta_move_ids != moves:
                raise UserError(
                    self.env._(
                        "A report already exists for this date with different folios."
                    )
                )
            return previous.action_open()
        other = (
            self.env["l10n_cl.electronic.document"]
            .sudo()
            .search_count(
                [
                    ("company_id", "=", self.company_id.id),
                    ("sii_environment", "=", "certification"),
                    ("document_code", "in", ["39", "41"]),
                    ("source_move_id.invoice_date", "=", moves[0].invoice_date),
                    ("source_move_id", "not in", moves.ids),
                ]
            )
        )
        if other:
            raise UserError(
                self.env._("Other boletas exist for this date. The set is incomplete.")
            )
        self._verify_request()
        content = compose_consumption(
            self.company_id,
            base64.b64decode(self.with_context(bin_size=False).request_xml),
        )
        return self._create_boleta_envelope(
            moves, "consumption", key, content
        ).action_open()


class AccountMove(models.Model):
    _inherit = "account.move"

    def issue_dte(self):
        self.ensure_one()
        if self.l10n_latam_document_type_id.code == "39":
            self._check_dte_source_access("39")
            self.env.cr.execute(
                "SELECT id FROM account_move WHERE id=%s FOR UPDATE", [self.id]
            )
            if (
                self.env["l10n_cl.sii.envelope.submission"]
                .sudo()
                .search_count([("boleta_move_ids", "in", self.ids)])
            ):
                raise UserError(
                    self.env._("This boleta belongs to a certification set.")
                )
        return super().issue_dte()

    def action_prepare_boleta_set(self):
        if not self.env.user.has_group("l10n_cl_dte_core.group_dte_manager"):
            raise AccessError(
                self.env._("A DTE manager must prepare the certification set.")
            )
        self.check_access("write")
        if (
            not self
            or len(self.company_id) != 1
            or self.company_id.dte_sii_environment != "certification"
        ):
            raise UserError(
                self.env._("Select documents of one company in certification.")
            )
        self.env.cr.execute(
            "SELECT id FROM account_move WHERE id IN %s ORDER BY id FOR UPDATE",
            [tuple(self.ids)],
        )
        model = self.env["l10n_cl.sii.envelope.submission"]
        previous = model.search(
            [("boleta_kind", "=", "set"), ("boleta_move_ids", "in", self.ids)]
        )
        if previous:
            if len(previous) == 1 and previous.boleta_move_ids == self:
                return previous.action_open()
            raise UserError(
                self.env._("At least one case already belongs to another set.")
            )
        if any(
            m.l10n_latam_document_type_id.code != "39"
            or m.state != "posted"
            or m.move_type != "out_invoice"
            or not re.fullmatch(r"CASO-[1-9][0-9]*", m.ref or "")
            for m in self
        ):
            raise UserError(
                self.env._("Select posted type 39 invoices with CASO-n references.")
            )
        if {m.ref for m in self} != {
            f"CASO-{i}" for i in range(1, len(self) + 1)
        } or len(set(self.mapped("invoice_date"))) != 1:
            raise UserError(
                self.env._("Cases must be consecutive, unique and issued on one date.")
            )
        if self[0].invoice_date > datetime.now(ZoneInfo("America/Santiago")).date():
            raise UserError(self.env._("The issue date is in the future in Chile."))
        if self._get_dte_source_documents():
            raise UserError(
                self.env._("One or more selected cases already have an issued DTE.")
            )
        documents = []
        for move in self.sorted(lambda m: int(m.ref.split("-")[1])):
            doc = DteIssuanceService().prepare(move, CertificationBoletaAdapter(), "39")
            move._sync_dte_folio(doc)
            documents.append(base64.b64decode(doc._get_signed_artifact().content))
        content = BoletaEnvelopeComposer().compose_batch(
            self.company_id, documents, "certification"
        )
        key = "BE-SET-" + "-".join(str(i) for i in sorted(self.ids))
        return model._create_boleta_envelope(self, "set", key, content).action_open()
