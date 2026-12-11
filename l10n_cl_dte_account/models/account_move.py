import base64

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)
from odoo.addons.l10n_cl_dte_xml.services.invoice_snapshot import InvoiceSnapshotService

from ..services.dte_issuance_adapter import InvoiceIssuanceAdapter

# Fields the signed DTE already states; changing them would desynchronize
# accounting from the document SII received.
DTE_PROTECTED_FIELDS = frozenset(
    {
        "partner_id",
        "invoice_date",
        "currency_id",
        "l10n_latam_document_type_id",
        "invoice_line_ids",
        "line_ids",
        "state",
        "dte_reference_ids",
    }
)


class AccountMove(models.Model):
    _inherit = "account.move"

    dte_document_ids = fields.One2many(
        "l10n_cl.electronic.document", "source_move_id", string="Electronic Documents"
    )
    dte_document_count = fields.Integer(
        string="DTE Documents", compute="_compute_dte_document_count"
    )
    dte_document_type_code = fields.Char(
        related="l10n_latam_document_type_id.code",
        string="DTE Document Type Code",
    )
    dte_issuance_available = fields.Boolean(compute="_compute_dte_issuance_available")
    dte_reference_ids = fields.One2many(
        "l10n_cl.dte.invoice.reference",
        "move_id",
        string="SII References",
        copy=False,
        help="Documents cited in the DTE, such as a purchase order or HES.",
    )

    def _get_dte_source_documents(self):
        """Discover complete evidence links, then authorize as the caller."""
        self.check_access("read")
        documents = self.env["l10n_cl.electronic.document"].browse(
            self.env["l10n_cl.electronic.document"]
            .sudo()
            .with_context(active_test=False)
            .search([("source_move_id", "in", self.ids)])
            .ids
        )
        documents.check_access("read")
        return documents

    def issue_dte(self):
        """Issue the selected Chilean DTE through the complete lifecycle."""
        self.ensure_one()
        if not self.env.user.has_group("l10n_cl_dte_core.group_dte_user"):
            raise AccessError(_("Only a DTE user can issue electronic documents."))
        allowed_types = self._get_dte_allowed_move_types(
            self.l10n_latam_document_type_id.code
            if self.l10n_latam_document_type_id
            else False
        )
        if self.state != "posted" or self.move_type not in allowed_types:
            raise UserError(_("Only posted customer documents can issue a DTE."))
        if not self.l10n_latam_document_type_id:
            raise UserError(_("Select a Chilean DTE document type before issuing."))
        document_code = self.l10n_latam_document_type_id.code
        adapter = self._get_dte_issuance_adapter(document_code)
        document = DteIssuanceService().issue(self, adapter, document_code)
        self._sync_dte_folio(document)
        return document

    def _sync_dte_folio(self, document):
        """The reserved CAF folio is the document number SII knows."""
        self.ensure_one()
        number = str(document.folio)
        current = self.l10n_latam_document_number
        if document.folio and not (current or "").lstrip("0") == number:
            self._check_dte_folio_free_in_journal(document)
            self.sudo().l10n_latam_document_number = number

    def _check_dte_folio_free_in_journal(self, document):
        """Refuse a folio that another posted entry of the journal already uses.

        Each SII environment numbers its folios from its first CAF, so a folio
        issued in Certification comes back in Production; an accounting journal
        keeps one number per posted entry.
        """
        document_type = self.l10n_latam_document_type_id
        number = str(document.folio)
        if not self._skip_format_document_number():
            number = document_type._format_document_number(number)
        clash = (
            self.sudo()
            .with_context(active_test=False)
            .search(
                [
                    ("id", "!=", self.id),
                    ("journal_id", "=", self.journal_id.id),
                    ("state", "=", "posted"),
                    ("name", "=", f"{document_type.doc_code_prefix} {number}"),
                ],
                limit=1,
            )
        )
        if clash:
            environments = dict(
                document._fields["sii_environment"]._description_selection(self.env)
            )
            raise UserError(
                _(
                    "Folio %(folio)s of the %(environment)s SII environment is "
                    "already the number of %(entry)s in journal %(journal)s. Each "
                    "SII environment numbers its folios from the start: issue this "
                    "environment's documents from another journal."
                )
                % {
                    "folio": document.folio,
                    "environment": environments.get(document.sii_environment),
                    "entry": clash.name,
                    "journal": self.journal_id.display_name,
                }
            )

    def _get_dte_issuance_adapter(self, document_code):
        self.ensure_one()
        if document_code in InvoiceSnapshotService.SUPPORTED_DOCUMENT_CODES:
            return InvoiceIssuanceAdapter()
        raise UserError(
            _("DTE document type %(code)s is not supported by this issuance flow.")
            % {"code": document_code}
        )

    def _check_dte_source_access(self, document_code):
        """Require accounting authority; source bridges may supply a narrower policy."""
        self.ensure_one()
        self.check_access("read")
        self.check_access("write")

    def _get_dte_allowed_move_types(self, document_code):
        """Return the accounting types supported by the selected DTE adapter."""
        self.ensure_one()
        return ("out_invoice",)

    @api.depends(
        "state", "move_type", "l10n_latam_document_type_id", "dte_document_ids"
    )
    def _compute_dte_issuance_available(self):
        for move in self:
            code = (
                move.l10n_latam_document_type_id.code
                if move.l10n_latam_document_type_id
                else False
            )
            try:
                move._get_dte_issuance_adapter(code)
                supported_types = move._get_dte_allowed_move_types(code)
                move.dte_issuance_available = bool(
                    code
                    and move.state == "posted"
                    and move.move_type in supported_types
                    and not move.dte_document_ids
                )
            except (UserError, ValueError):
                move.dte_issuance_available = False

    @api.depends("dte_document_ids")
    def _compute_dte_document_count(self):
        for move in self:
            move.dte_document_count = len(move.dte_document_ids)

    def _dte_protected_fields(self):
        """Extension point for addons that add fiscal fields to the move."""
        return set(DTE_PROTECTED_FIELDS)

    def _has_binding_dte(self):
        """A DTE binds the move unless SII rejected it."""
        return any(
            document.fiscal_state != "rejected"
            for document in self.sudo().dte_document_ids
        )

    def write(self, vals):
        if self._dte_protected_fields().intersection(vals) and any(
            move._has_binding_dte() for move in self
        ):
            raise UserError(
                _(
                    "This document has an issued DTE: its partner, date, type, "
                    "lines and state cannot change. Issue a credit or debit note "
                    "instead."
                )
            )
        return super().write(vals)

    def unlink(self):
        if any(move._has_binding_dte() for move in self):
            raise UserError(_("A document with an issued DTE cannot be deleted."))
        return super().unlink()

    def action_view_dte_documents(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "l10n_cl_dte_core.action_electronic_document"
        )
        action["domain"] = [("source_move_id", "=", self.id)]
        documents = self.dte_document_ids
        if len(documents) == 1:
            action["views"] = [(False, "form")]
            action["res_id"] = documents.id
        return action

    @api.onchange("l10n_latam_document_type_id")
    def _onchange_l10n_latam_document_type_id(self):
        result = super()._onchange_l10n_latam_document_type_id()
        for move in self.filtered(
            lambda item: (
                item.state == "draft"
                and item.posted_before
                and not item.dte_document_ids
            )
        ):
            move.l10n_latam_document_number = False
            move.name = False
            move._compute_name()
        return result

    def _select_dte_caf(self, environment, document_code):
        self.ensure_one()
        selected_id = self.env.context.get("dte_caf_authorization_id")
        domain = [
            ("company_id", "=", self.company_id.id),
            ("document_code", "=", document_code),
            ("sii_environment", "=", environment),
            ("state", "=", "validated"),
            "|",
            ("date_to", "=", False),
            ("date_to", ">=", fields.Date.context_today(self)),
        ]
        if selected_id:
            domain.append(("id", "=", selected_id))
        # Several current CAFs are used in folio order, oldest range first;
        # an exhausted CAF leaves the "validated" state and drops out.
        authorizations = self.env["l10n_cl.caf.authorization"].search(
            domain, order="folio_start asc, id asc", limit=1
        )
        if not authorizations:
            raise UserError(
                _(
                    "Load a current validated CAF for DTE type %(code)s "
                    "before issuance."
                )
                % {"code": document_code}
            )
        authorizations._check_caf_integrity()
        return authorizations

    def _create_dte_artifact(
        self, document, role, xml_bytes, producer_version="l10n_cl_dte_account/18.0"
    ):
        return self.env["l10n_cl.electronic.artifact"].create(
            {
                "document_id": document.id,
                "role": role,
                "content": base64.b64encode(xml_bytes),
                "mimetype": "application/xml",
                "encoding": "ISO-8859-1",
                "producer_version": producer_version,
            }
        )
