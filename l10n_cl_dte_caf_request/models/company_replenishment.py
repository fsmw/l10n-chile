# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from ..services.sii_caf_client import CAF_DOCUMENT_CODES

MANAGER = "l10n_cl_dte_core.group_dte_manager"
OWNERS = {
    "certification": "caf_certification_operator_id",
    "production": "caf_production_operator_id",
}


LEGACY = {
    "certification": "caf_existing_certification_rules",
    "production": "caf_existing_production_rules",
}
PROTECTED = set(OWNERS.values()) | set(LEGACY.values())


class ResCompany(models.Model):
    _inherit = "res.company"

    caf_existing_certification_rules = fields.Boolean(
        copy=False, readonly=True, groups=MANAGER
    )
    caf_existing_production_rules = fields.Boolean(
        copy=False, readonly=True, groups=MANAGER
    )
    caf_certification_operator_id = fields.Many2one(
        "res.users", readonly=True, copy=False, groups=MANAGER
    )
    caf_production_operator_id = fields.Many2one(
        "res.users", readonly=True, copy=False, groups=MANAGER
    )
    caf_auto_replenish = fields.Boolean(
        string="Automatically replenish folios",
        compute="_compute_caf_auto",
        inverse="_set_caf_auto",
        groups=MANAGER,
        help="Applies only to this company and the selected SII environment. Turning it off stops future automatic requests; existing folios remain valid.",
    )

    @api.depends(
        "dte_sii_environment",
        "caf_certification_operator_id",
        "caf_production_operator_id",
        "caf_existing_certification_rules",
        "caf_existing_production_rules",
    )
    def _compute_caf_auto(self):
        for company in self:
            key = OWNERS.get(company.dte_sii_environment)
            company.caf_auto_replenish = bool(
                key and (company[key] or company[LEGACY[company.dte_sii_environment]])
            )

    @api.model_create_multi
    def create(self, vals_list):
        if any(PROTECTED.intersection(vals) for vals in vals_list) or any(
            self.env.context.get("default_" + key) for key in PROTECTED
        ):
            raise AccessError(self.env._("Use the automatic replenishment switch."))
        return super().create(vals_list)

    def write(self, vals):
        if PROTECTED.intersection(vals):
            raise AccessError(self.env._("Use the automatic replenishment switch."))
        return super().write(vals)

    def _set_caf_auto(self):
        for company in self:
            if company not in self.env.companies or not self.env.user.has_group(
                MANAGER
            ):
                raise AccessError(
                    self.env._(
                        "Only a DTE manager of this company may change replenishment."
                    )
                )
            key = OWNERS.get(company.dte_sii_environment)
            if not key:
                raise UserError(self.env._("Choose Certification or Production first."))
            enabled = company.caf_auto_replenish
            super(ResCompany, company).write(
                {
                    key: self.env.uid if enabled else False,
                    LEGACY[company.dte_sii_environment]: False,
                }
            )
            if enabled:
                self.env["l10n_cl.caf.replenishment.rule"].search(
                    [
                        ("company_id", "=", company.id),
                        ("environment", "=", company.dte_sii_environment),
                        ("approval_mode", "=", "automatic"),
                        ("active", "=", True),
                    ]
                ).write({"use_sii_maximum": True})
                for cron in ("ir_cron_sii_registry", "ir_cron_caf_replenishment_scan"):
                    self.env.ref("l10n_cl_dte_caf_request." + cron).sudo()._trigger()

    def _ensure_replenishment_rules(self):
        self.ensure_one()
        key = OWNERS.get(self.dte_sii_environment)
        operator = self[key] if key else False
        if (
            not operator
            or not operator.active
            or self not in operator.company_ids
            or not operator.has_group(MANAGER)
        ):
            return
        rules = (
            self.env["l10n_cl.caf.replenishment.rule"]
            .sudo()
            .with_context(active_test=False)
        )
        domain = [
            ("company_id", "=", self.id),
            ("environment", "=", self.dte_sii_environment),
        ]
        existing = set(rules.search(domain).mapped("document_code"))
        for code in sorted(
            set(self.sii_authorized_type_ids.mapped("code"))
            & set(dict(CAF_DOCUMENT_CODES)) - existing
        ):
            if self._registry_allows(code, self.dte_sii_environment):
                rules.create(
                    {
                        "company_id": self.id,
                        "environment": self.dte_sii_environment,
                        "document_code": code,
                        "threshold": 1,
                        "approval_mode": "automatic",
                        "execution_user_id": operator.id,
                        "use_sii_maximum": True,
                    }
                )
