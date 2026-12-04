# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import logging
from datetime import timedelta

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..services.caf_errors import SiiCafError
from ..services.sii_authorizations import query_authorizations

_logger = logging.getLogger(__name__)
PROTECTED = {"registry_type_ids", "registry_vat", "registry_checked_at"}


class SigningProfile(models.Model):
    _inherit = "l10n_cl.dte.signing.profile"

    registry_type_ids = fields.Many2many(
        "l10n_latam.document.type", readonly=True, copy=False
    )
    registry_vat = fields.Char(readonly=True, copy=False)
    registry_checked_at = fields.Datetime(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        if any(PROTECTED.intersection(vals) for vals in vals_list):
            raise AccessError(
                self.env._("Only the SII registry can supply these values.")
            )
        return super().create(
            [
                dict(
                    vals,
                    registry_checked_at=False,
                    registry_vat=False,
                    registry_type_ids=[Command.clear()],
                )
                for vals in vals_list
            ]
        )

    def write(self, vals):
        if PROTECTED.intersection(vals):
            raise AccessError(
                self.env._("Only the SII registry can supply these values.")
            )
        if {"company_id", "sii_environment", "certificate_id", "active"}.intersection(
            vals
        ):
            vals = dict(
                vals,
                registry_checked_at=False,
                registry_vat=False,
                registry_type_ids=[Command.clear()],
            )
        return super().write(vals)

    def _refresh_registry(self):
        self.ensure_one()
        company = self.company_id
        codes = query_authorizations(company, self.sii_environment)
        types = (
            self.env["l10n_latam.document.type"]
            .with_context(active_test=False)
            .search(
                [
                    ("country_id", "=", self.env.ref("base.cl").id),
                    ("code", "in", list(codes)),
                ]
            )
        )
        if set(types.mapped("code")) != codes:
            raise UserError(
                self.env._(
                    "The Chilean document catalog does not contain all "
                    "the authorized types."
                )
            )
        super().write(
            {
                "registry_vat": company.vat,
                "registry_checked_at": fields.Datetime.now(),
                "registry_type_ids": [Command.set(types.ids)],
            }
        )
        company.invalidate_recordset(
            ["sii_authorized_type_ids", "sii_registry_checked_at"]
        )


class ResCompany(models.Model):
    _inherit = "res.company"

    sii_authorized_type_ids = fields.Many2many(
        "l10n_latam.document.type",
        string="SII authorized document types",
        compute="_compute_registry",
    )
    sii_registry_checked_at = fields.Datetime(
        string="Last successful SII registry check", compute="_compute_registry"
    )

    def _registry_profile(self):
        self.ensure_one()
        return (
            self.env["l10n_cl.dte.signing.profile"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.id),
                    ("sii_environment", "=", self.dte_sii_environment),
                    ("is_synthetic", "=", False),
                    ("active", "=", True),
                ],
                limit=1,
            )
            if self.dte_sii_environment in ("production", "certification")
            else self.env["l10n_cl.dte.signing.profile"]
        )

    @api.depends("vat", "dte_sii_environment")
    def _compute_registry(self):
        for company in self:
            profile = company._registry_profile()
            valid = profile and profile.registry_vat == company.vat
            company.sii_authorized_type_ids = (
                profile.registry_type_ids if valid else False
            )
            company.sii_registry_checked_at = (
                profile.registry_checked_at if valid else False
            )

    def _registry_allows(self, code, environment):
        self.ensure_one()
        checked = self.sii_registry_checked_at
        return (
            self.dte_sii_environment == environment
            and checked
            and checked >= fields.Datetime.now() - timedelta(days=1)
            and code in self.sii_authorized_type_ids.mapped("code")
        )

    def action_refresh_sii_registry(self):
        self.ensure_one()
        if self not in self.env.companies or not self.env.user.has_group(
            "l10n_cl_dte_core.group_dte_manager"
        ):
            raise AccessError(
                self.env._("Only a DTE manager of this company may query the registry.")
            )
        profile = self._registry_profile()
        if not profile:
            raise UserError(
                self.env._(
                    "Configure a real signing profile for this environment first."
                )
            )
        try:
            profile._refresh_registry()
        except SiiCafError as error:
            raise UserError(
                self.env._("Could not read the SII registry (%s).", error.code)
            ) from None
        return True

    @api.model
    def _cron_refresh_sii_registry(self):
        profiles = (
            self.env["l10n_cl.dte.signing.profile"]
            .sudo()
            .search(
                [
                    ("active", "=", True),
                    ("is_synthetic", "=", False),
                    ("sii_environment", "in", ["production", "certification"]),
                ]
            )
        )
        for profile in profiles:
            company = profile.company_id
            if (
                company.dte_sii_environment != profile.sii_environment
                or not company.vat
            ):
                continue
            if (
                profile.registry_vat == company.vat
                and profile.registry_checked_at
                and profile.registry_checked_at
                > fields.Datetime.now() - timedelta(hours=23)
            ):
                continue
            manager = (
                self.env["res.users"]
                .sudo()
                .search(
                    [
                        ("active", "=", True),
                        ("company_ids", "in", company.ids),
                        (
                            "groups_id",
                            "in",
                            self.env.ref("l10n_cl_dte_core.group_dte_manager").ids,
                        ),
                    ],
                    limit=1,
                )
            )
            if not manager:
                continue
            try:
                with self.env.cr.savepoint():
                    profile.with_user(manager).with_company(company)._refresh_registry()
            except (SiiCafError, UserError) as error:
                _logger.warning(
                    "SII registry refresh failed for company %s (%s)",
                    company.id,
                    type(error).__name__,
                )
