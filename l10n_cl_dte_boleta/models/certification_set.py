# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import base64
import hashlib

from odoo import Command, fields, models
from odoo.exceptions import UserError

from ..services.certification_set import (
    BoletaSetTransport,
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
