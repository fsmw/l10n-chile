# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import _, fields, models
from odoo.exceptions import UserError

ACTIVE_POS_SESSION_STATES = ("opening_control", "opened", "closing_control")


class ResCompany(models.Model):
    _inherit = "res.company"

    dte_pos_accounting_mode = fields.Selection(
        selection=[
            ("per_order_invoice", "Invoice per POS order (standard accounting)"),
            ("session_summary", "DTE per order, accounting at session close"),
        ],
        string="POS DTE Accounting Mode",
        default="per_order_invoice",
        required=True,
        index=True,
        copy=False,
        groups="l10n_cl_dte_core.group_dte_manager",
    )

    def write(self, vals):
        """Protect the company policy while a POS session is active."""
        if "dte_pos_accounting_mode" in vals:
            for company in self:
                if (
                    vals["dte_pos_accounting_mode"]
                    != company.sudo().dte_pos_accounting_mode
                ):
                    company._check_no_active_pos_session("dte_pos_accounting_mode")
        return super().write(vals)

    def _check_no_active_pos_session(self, field_name):
        """Refuse a POS DTE policy change while a session of the company is active.

        A session captures the policy when it is created, before its opening
        cash is confirmed, and the POS screen loads it then. Changing the
        policy afterwards would leave the screen and the session disagreeing.
        The message names the blocking POS and how to release each session.
        """
        self.ensure_one()
        sessions = (
            self.env["pos.session"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.id),
                    ("state", "in", ACTIVE_POS_SESSION_STATES),
                ]
            )
        )
        if not sessions:
            return
        waiting = sessions.filtered(lambda session: session.state == "opening_control")
        # _() falls back to the user's language when the context has none;
        # use the same language for the field label.
        label_env = self.with_context(lang=self.env.lang or self.env.user.lang).env
        lines = [
            _('Close all active POS sessions before changing "%(setting)s".')
            % {"setting": self._fields[field_name]._description_string(label_env)}
        ]
        if waiting:
            lines.append(
                _(
                    "Waiting for the opening cash: %(pos)s. To discard a session "
                    "without orders, open that POS and close the opening cash "
                    "dialog without confirming it; closing the browser tab is not "
                    "enough. Otherwise open and close the session."
                )
                % {"pos": _pos_names(waiting)}
            )
        if sessions - waiting:
            lines.append(
                _("Open or closing: %(pos)s.") % {"pos": _pos_names(sessions - waiting)}
            )
        raise UserError("\n".join(lines))


def _pos_names(sessions):
    return ", ".join(sorted(set(sessions.config_id.mapped("name"))))
