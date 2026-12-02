# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from odoo import fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)

from ..services.boleta_envelope_composer import BoletaEnvelopeComposer
from ..services.boleta_issuance_adapter import BoletaIssuanceAdapter
from ..services.certification_set import CertificationBoletaAdapter


class AccountMove(models.Model):
    _inherit = "account.move"

    dte_boleta_payment_method = fields.Selection(
        [
            ("1", "Cash"),
            ("2", "Electronic payment"),
            ("3", "Electronic transfer"),
            ("4", "Cheque"),
            ("5", "Other"),
        ],
        string="Boleta Payment Method",
        help=(
            "Required for boletas whose total exceeds the annual 135 UF limit. "
            "For cash, the receiver email and phone are also required."
        ),
        copy=False,
    )

    def _get_dte_issuance_adapter(self, document_code):
        """Select a dedicated format adapter for Chilean electronic boletas."""
        self.ensure_one()
        if str(document_code) in BoletaIssuanceAdapter.SUPPORTED_DOCUMENT_CODES:
            return BoletaIssuanceAdapter()
        return super()._get_dte_issuance_adapter(document_code)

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
