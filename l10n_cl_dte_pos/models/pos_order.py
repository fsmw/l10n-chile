# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)

from ..services.pos_boleta_issuance_adapter import PosBoletaIssuanceAdapter
from ..services.pos_boleta_snapshot import PosBoletaSnapshotService

_logger = logging.getLogger(__name__)

_NATIVE_INVOICE = object()
_RECEIPT_STATES = ("signed", "queued")


class PosOrder(models.Model):
    _inherit = "pos.order"

    @api.model
    def _process_order(self, order, existing_order):
        session = self.env["pos.session"].browse(order.get("session_id")).exists()
        order["to_invoice"] = self._get_pos_dte_to_invoice(order, session)
        return super()._process_order(order, existing_order)

    dte_document_ids = fields.One2many(
        comodel_name="l10n_cl.electronic.document",
        inverse_name="source_pos_order_id",
        string="DTE Documents",
        readonly=True,
    )
    dte_related_document_ids = fields.Many2many(
        comodel_name="l10n_cl.electronic.document",
        string="Related DTE Documents",
        compute="_compute_dte_related_documents",
        readonly=True,
    )
    dte_document_count = fields.Integer(
        string="DTE Document Count",
        compute="_compute_dte_document_count",
    )
    dte_document_code = fields.Selection(
        selection=[("39", "Boleta electrónica"), ("41", "Boleta exenta electrónica")],
        string="DTE Type",
        compute="_compute_dte_document_code",
        readonly=True,
    )
    dte_issuance_state = fields.Selection(
        selection=[
            ("not_issued", "Not issued"),
            ("queued", "Queued"),
            ("processing", "Processing"),
            ("accepted", "Accepted"),
            ("rejected", "Rejected"),
            ("unknown", "Unknown"),
            ("review_required", "Review required"),
        ],
        string="DTE Status",
        compute="_compute_dte_issuance_state",
        readonly=True,
    )

    dte_issuance_error = fields.Text(
        string="DTE Issuance Error",
        readonly=True,
        copy=False,
        help="Why the boleta of this paid order could not be issued yet. The "
        "session cannot close until it is issued.",
    )
    # The POS receipt prints these values; the POS loads every order field.
    dte_receipt_document_code = fields.Char(
        string="Receipt DTE Type", compute="_compute_dte_receipt_stamp"
    )
    dte_receipt_folio = fields.Integer(
        string="Receipt DTE Folio", compute="_compute_dte_receipt_stamp"
    )
    dte_receipt_barcode = fields.Char(
        string="Receipt SII Stamp", compute="_compute_dte_receipt_stamp"
    )
    dte_receipt_resolution_number = fields.Char(
        string="Receipt SII Resolution Number", compute="_compute_dte_receipt_stamp"
    )
    dte_receipt_resolution_year = fields.Char(
        string="Receipt SII Resolution Year", compute="_compute_dte_receipt_stamp"
    )
    dte_receipt_environment = fields.Char(
        string="Receipt SII Environment", compute="_compute_dte_receipt_stamp"
    )

    @api.depends("dte_document_ids", "account_move.dte_document_ids")
    def _compute_dte_related_documents(self):
        for order in self:
            order.dte_related_document_ids = order._get_pos_dte_documents()

    @api.depends("dte_related_document_ids")
    def _compute_dte_document_count(self):
        """Count the electronic documents linked to this order."""
        for order in self:
            order.dte_document_count = len(order.dte_related_document_ids)

    @api.depends("lines.tax_ids", "state", "account_move.l10n_latam_document_type_id")
    def _compute_dte_document_code(self):
        """Select boleta type from the effective taxes on POS lines."""
        from odoo.addons.l10n_cl_dte_xml.services.invoice_snapshot import (
            InvoiceSnapshotService,
        )

        classifier = InvoiceSnapshotService()
        for order in self:
            if order.account_move and order.account_move.l10n_latam_document_type_id:
                code = order.account_move.l10n_latam_document_type_id.code
                order.dte_document_code = code if code in {"39", "41"} else False
                continue
            lines = order.lines.filtered(lambda line: line.product_id and line.qty > 0)
            taxes = lines.mapped("tax_ids")
            taxable = bool(taxes) and classifier._is_taxable_19_percent(taxes)
            order.dte_document_code = "39" if taxable else ("41" if lines else False)

    @api.depends("dte_related_document_ids")
    def _compute_dte_issuance_state(self):
        """Expose a summary status without replacing DTE lifecycle states."""
        state_map = {
            "submitted": "processing",
            "processing": "processing",
            "accepted": "accepted",
            "rejected": "rejected",
            "outcome_unknown": "unknown",
        }
        for order in self:
            documents = order.dte_related_document_ids
            if not documents:
                order.dte_issuance_state = "not_issued"
            elif len(documents) != 1 or documents.preparation_state != "queued":
                order.dte_issuance_state = "review_required"
            else:
                order.dte_issuance_state = state_map.get(
                    documents.fiscal_state, "queued"
                )

    @api.depends(
        "dte_related_document_ids.preparation_state",
        "dte_related_document_ids.artifact_ids",
    )
    def _compute_dte_receipt_stamp(self):
        """Give the POS receipt the folio and SII stamp of the issued boleta."""
        for order in self:
            order.update(order._get_dte_receipt_stamp_values())

    def _get_dte_receipt_stamp_values(self):
        """Return the receipt values; never raise, the sale is already saved."""
        self.ensure_one()
        values = {
            "dte_receipt_document_code": False,
            "dte_receipt_folio": 0,
            "dte_receipt_barcode": False,
            "dte_receipt_resolution_number": False,
            "dte_receipt_resolution_year": False,
            "dte_receipt_environment": False,
        }
        documents = (
            self.sudo()
            ._get_pos_dte_documents()
            .filtered(
                lambda document: document.document_code in {"39", "41"}
                and document.preparation_state in _RECEIPT_STATES
            )
        )
        if len(documents) != 1:
            return values
        resolution = documents._dte_print_resolution()
        values.update(
            {
                "dte_receipt_document_code": documents.document_code,
                "dte_receipt_folio": documents.folio,
                "dte_receipt_resolution_number": resolution["resolution_number"],
                "dte_receipt_resolution_year": str(resolution["resolution_year"])
                or False,
                "dte_receipt_environment": documents.sii_environment,
            }
        )
        try:
            values["dte_receipt_barcode"] = documents._dte_print_ted_barcode()
        except (UserError, TypeError, ValueError):
            _logger.warning(
                "POS order %s: could not render the SII stamp of DTE %s.",
                self.id,
                documents.id,
                exc_info=True,
            )
        return values

    def _process_saved_order(self, draft):
        """Issue only after the native paid-order processing succeeds."""
        self._check_pos_dte_order_before_processing(draft)
        result = super()._process_saved_order(draft)
        if not draft and self.state in {"paid", "invoiced"}:
            self._issue_pos_boleta_or_defer()
        return result

    def _can_defer_pos_dte_issuance(self):
        """Return whether a refused issuance may leave this paid order pending."""
        self.ensure_one()
        return True

    def _issue_pos_boleta_or_defer(self):
        """Issue the boleta, or keep the paid sale and its boleta pending.

        Rolling back the sale would leave its payment only in the POS
        browser, which later books it again in another session.
        """
        self.ensure_one()
        if not self._can_defer_pos_dte_issuance():
            return self._issue_pos_boleta_if_required()
        return self._try_issue_pos_boleta()

    def _try_issue_pos_boleta(self):
        """Issue in a savepoint; record a refusal on the order instead of raising.

        Only user errors are recorded. Any other error, such as a database
        conflict while reserving the folio, rolls back the whole request.
        """
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                documents = self._issue_pos_boleta_if_required()
        except UserError as error:
            message = str(error)
            _logger.warning(
                "POS order %s: its boleta is pending: %s", self.pos_reference, message
            )
            self.sudo().dte_issuance_error = message
            return self.env["l10n_cl.electronic.document"]
        if self.dte_issuance_error:
            self.sudo().dte_issuance_error = False
        return documents

    def action_issue_pending_dte(self):
        """Issue the pending boleta of each order, or report why it is pending."""
        for order in self:
            if order._get_pos_dte_documents():
                continue
            if not order._try_issue_pos_boleta():
                raise UserError(
                    _("The boleta of order %(order)s is still pending: %(error)s")
                    % {
                        "order": order.pos_reference or order.name,
                        "error": order.dte_issuance_error,
                    }
                )
        return True

    def _get_pos_dte_documents(self):
        self.ensure_one()
        if self.company_id.country_id.code != "CL":
            return self.env["l10n_cl.electronic.document"]
        documents = self.dte_document_ids
        if self.account_move:
            documents |= self.account_move.dte_document_ids
        return documents

    def _issue_pos_boleta_if_required(self):
        self.ensure_one()
        if self.company_id.country_id.code != "CL":
            return self.env["l10n_cl.electronic.document"]
        code = self.dte_document_code
        if code not in {"39", "41"}:
            raise UserError(_("Only Chilean boletas 39 and 41 are supported."))
        if not self.env.user.has_group("l10n_cl_dte_core.group_dte_user"):
            raise AccessError(_("The POS operator needs the DTE User group."))
        if self.session_id.dte_pos_accounting_mode == "per_order_invoice":
            invoice = self.account_move
            if not invoice or invoice.state != "posted":
                raise UserError(_("The POS order does not have its posted invoice."))
            if not invoice.l10n_latam_document_type_id or (
                invoice.l10n_latam_document_type_id.code != code
            ):
                raise UserError(
                    _("The POS invoice type does not match its effective taxes.")
                )
            if invoice.dte_document_ids:
                return invoice.dte_document_ids
            return DteIssuanceService().issue(
                invoice, invoice._get_dte_issuance_adapter(code), code
            )
        if self.session_id.dte_pos_accounting_mode != "session_summary":
            raise UserError(_("The POS session has an unsupported DTE mode."))
        if self.state != "paid":
            raise UserError(_("A POS order must be paid before DTE issuance."))
        if self.dte_document_ids:
            return self.dte_document_ids
        return DteIssuanceService().issue(
            self, self._get_pos_boleta_issuance_adapter(), code
        )

    def action_view_dte_documents(self):
        """Open DTEs linked directly or through this order's invoice."""
        self.ensure_one()
        documents = self._get_pos_dte_documents()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "l10n_cl_dte_core.action_electronic_document"
        )
        action["domain"] = [("id", "in", documents.ids)]
        if len(documents) == 1:
            action["views"] = [(False, "form")]
            action["res_id"] = documents.id
        return action

    def _check_dte_invoice_binding(self, moves):
        actor_moves = moves.with_user(self.env.user)
        if not actor_moves:
            return
        actor_moves.check_access("read")
        chilean = actor_moves.filtered(
            lambda move: move.company_id.country_id.code == "CL"
        )
        if chilean:
            chilean.check_access("write")

    @api.model_create_multi
    def create(self, vals_list):
        default = self.default_get(["account_move"]).get("account_move")
        ids = {vals.get("account_move", default) for vals in vals_list} - {False, None}
        if ids:
            self._check_dte_invoice_binding(self.env["account.move"].browse(ids))
        return super().create(vals_list)

    def write(self, vals):
        if "account_move" in vals:
            native = self.env.context.get("_dte_native_invoice") == (
                _NATIVE_INVOICE,
                self.env.uid,
                tuple(self.ids),
            )
            if not (
                native
                and len(self) == 1
                and not self.account_move
                and vals["account_move"]
            ):
                self._check_dte_invoice_binding(
                    self.account_move
                    | self.env["account.move"].browse(vals["account_move"])
                )
        return super().write(vals)

    def unlink(self):
        if self.account_move:
            self._check_dte_invoice_binding(self.account_move)
        return super().unlink()

    def action_pos_order_invoice(self):
        # Refuse before the native flow writes to_invoice on the order.
        self._check_pos_dte_order_has_no_boleta()
        return super().action_pos_order_invoice()

    def _create_invoice(self, move_vals):
        self.ensure_one()
        self.check_access("read")
        self.check_access("write")
        if self.account_move or move_vals.get("pos_order_ids") != self.ids:
            raise AccessError(_("Create the invoice only for its original POS order."))
        self._check_pos_dte_order_has_no_boleta()
        scoped = self.with_context(
            _dte_native_invoice=(_NATIVE_INVOICE, self.env.uid, tuple(self.ids))
        )
        return (
            super(PosOrder, scoped)
            ._create_invoice(move_vals)
            .with_context(_dte_native_invoice=None)
        )

    def _check_pos_dte_order_has_no_boleta(self):
        """Refuse a second boleta for a sale whose order already issued one.

        In session summary mode the boleta belongs to the order itself. The
        invoice of that order is typed 39 or 41 and could issue another one.
        """
        for order in self:
            chilean = order.company_id.country_id.code == "CL"
            if chilean and order.sudo().dte_document_ids:
                raise UserError(
                    _(
                        "POS order %(order)s already has its boleta; another "
                        "boleta cannot be issued for the same sale."
                    )
                    % {"order": order.pos_reference or order.name}
                )

    def _check_dte_invoice_source(self, move, document_code):
        if (
            document_code not in {"39", "41"}
            or move.move_type != "out_invoice"
            or self.amount_total < 0
        ):
            raise AccessError(_("Use a native POS boleta invoice."))

    def _prepare_invoice_vals(self):
        return self._prepare_pos_dte_invoice_vals(super()._prepare_invoice_vals())

    def _prepare_pos_dte_invoice_vals(self, vals):
        if self.company_id.country_id.code != "CL":
            return vals
        code = self.dte_document_code
        if code not in {"39", "41"}:
            raise UserError(_("Only Chilean boletas 39 and 41 are supported."))
        document_type = self.env["l10n_latam.document.type"].search(
            [
                ("country_id", "=", self.company_id.country_id.id),
                ("code", "=", code),
            ],
            limit=1,
        )
        if not document_type:
            raise UserError(_("Configure Chilean DTE type %s first.") % code)
        vals["l10n_latam_document_type_id"] = document_type.id
        payments = self.payment_ids.filtered(
            lambda payment: payment.amount > 0 and not payment.is_change
        )
        payment_codes = payments.mapped(
            "payment_method_id.l10n_cl_dte_boleta_payment_method"
        )
        unique_codes = set(payment_codes) - {False}
        if payments and all(payment_codes) and len(unique_codes) == 1:
            vals["dte_boleta_payment_method"] = unique_codes.pop()
        return vals

    @api.model
    def _get_pos_dte_to_invoice(self, payload, session):
        if session and session.company_id.country_id.code == "CL":
            mode = (
                session.dte_pos_accounting_mode
                or session.company_id.sudo().dte_pos_accounting_mode
            )
            if mode in {"per_order_invoice", "session_summary"}:
                return mode == "per_order_invoice"
        return payload.get("to_invoice", False)

    def _check_pos_dte_order_before_processing(self, draft):
        """Refuse, before saving, what the cashier must correct on screen.

        Unsupported refunds stay closed unless an extension validates them.
        Receiver, line and payment errors are refused here too: once the sale
        is saved its boleta would stay pending with no way to correct them.
        """
        if draft or self.company_id.country_id.code != "CL":
            return
        if any(line.qty < 0 for line in self.lines):
            raise UserError(
                _(
                    "POS refunds and exchanges require a referenced credit note. "
                    "This POS DTE flow does not support them yet."
                )
            )
        if self._can_defer_pos_dte_issuance():
            PosBoletaSnapshotService().validate_cashier_data(
                self, self.dte_document_code
            )

    def _get_pos_boleta_issuance_adapter(self):
        return PosBoletaIssuanceAdapter()
