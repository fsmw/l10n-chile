# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.l10n_cl_dte_caf_request.services.sii_caf_client import (
    certificate_material,
)
from odoo.addons.l10n_cl_dte_gateway.services.sii_caf_web_client import SiiCafWebClient

from .portal import SetDownloadRequired, activity_params, canonical_track, submit_review


class EnvelopeSubmission(models.Model):
    _inherit = "l10n_cl.sii.envelope.submission"

    boleta_review_state = fields.Selection(
        [
            ("queued", "Queued"),
            ("unknown", "Awaiting confirmation of dispatch"),
            ("download", "SII requires the official set download"),
            ("pending", "Awaiting SETMAIL"),
            ("approved", "Set approved"),
            ("rejected", "Set rejected"),
        ],
        readonly=True,
        copy=False,
    )
    boleta_review_set = fields.Char(string="SII set identifier", readonly=True)
    boleta_review_detail = fields.Text(string="SII review result", readonly=True)
    boleta_review_receipt = fields.Binary(
        string="Signed SII email", readonly=True, attachment=True
    )

    def _lock_review(self):
        self.ensure_one()
        self.env.cr.execute(
            "SELECT id FROM l10n_cl_sii_envelope_submission WHERE id=%s FOR UPDATE",
            [self.id],
        )
        self.invalidate_recordset()

    def _check_review(self):
        self._check_manager()
        if (
            self.environment != "certification"
            or self.boleta_kind != "set"
            or self.state != "accepted"
            or not canonical_track(self.track_id)
        ):
            raise UserError(
                _("Select an accepted certification boleta set with a Track ID.")
            )

    def action_request_boleta_review(self):
        self.ensure_one()
        self._check_review()
        self._lock_review()
        if self.boleta_review_state in (False, "download"):
            self._write_internal({"boleta_review_state": "queued"})
            self.with_delay(
                identity_key=f"sii-boleta-review-{self.id}"
            )._job_request_boleta_review()
        return self.action_open()

    def _job_request_boleta_review(self):
        self.ensure_one()
        self._check_review()
        if self.boleta_review_state != "queued":
            return
        client = SiiCafWebClient(environment="certification")
        try:
            login = client.authenticate(
                *certificate_material(self.company_id, "certification")
            )
            params = activity_params(client, login, self.company_id.vat)
            # Commit the claim before the external POST. A worker restart must
            # never submit a second review after an ambiguous network outcome.
            with self.env.registry.cursor() as cr:
                record = self.with_env(
                    api.Environment(cr, self.env.uid, dict(self.env.context))
                )
                record._lock_review()
                if record.boleta_review_state != "queued":
                    return
                record._check_review()
                record._write_internal({"boleta_review_state": "unknown"})
            try:
                submit_review(client, login, params, self.track_id)
                state = "pending"
            except SetDownloadRequired:
                state = "download"
            with self.env.registry.cursor() as cr:
                record = self.with_env(
                    api.Environment(cr, self.env.uid, dict(self.env.context))
                )
                record._lock_review()
                if record.boleta_review_state == "unknown":
                    record._write_internal({"boleta_review_state": state})
        finally:
            client.close()
