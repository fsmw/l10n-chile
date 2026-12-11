# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import hashlib
import re
from io import BytesIO

from lxml import etree
from pypdf import PdfReader

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.l10n_cl_dte_core.tools.xml_safety import safe_fromstring
from odoo.addons.l10n_cl_dte_note.services.note_xml_composer import NoteXmlComposer
from odoo.addons.l10n_cl_dte_xml.services.xml_composer import DteXmlComposer

_SUPPORTED_CODES = {"33", "34", "39", "41", "61", "56"}
# The SII reviews the print the company uses, so these samples are the fiscal
# print of the invoice or note: original and, for invoices, the cedible copy.
_FISCAL_PRINT_CODES = {"33", "34", "56", "61"}


class DteReportSample(models.Model):
    _name = "l10n_cl.dte.report.sample"
    _description = "Chilean DTE Print Sample"
    _order = "create_date desc, id desc"
    _check_company_auto = True
    _sql_constraints = [
        (
            "document_sample_uniq",
            "unique(document_id)",
            "A DTE can only have one report sample.",
        ),
    ]

    name = fields.Char(required=True, copy=False, index=True)
    company_id = fields.Many2one(
        "res.company", required=True, index=True, ondelete="restrict"
    )
    document_id = fields.Many2one(
        "l10n_cl.electronic.document",
        required=True,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    signed_artifact_id = fields.Many2one(
        "l10n_cl.electronic.artifact",
        required=True,
        readonly=True,
        ondelete="restrict",
        check_company=True,
    )
    document_code = fields.Char(related="document_id.document_code", store=True)
    folio = fields.Integer(related="document_id.folio", store=True)
    state = fields.Selection(
        [("draft", "Draft"), ("generated", "Generated")],
        required=True,
        default="draft",
        readonly=True,
        copy=False,
        index=True,
    )
    pdf_content = fields.Binary(
        attachment=True,
        readonly=True,
        copy=False,
        groups="l10n_cl_dte_core.group_dte_manager",
    )
    pdf_filename = fields.Char(readonly=True, copy=False)
    pdf_sha256 = fields.Char(readonly=True, copy=False, index=True)
    generated_at = fields.Datetime(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        self._check_manager()
        normalized = []
        for incoming in vals_list:
            values = incoming.copy()
            if {
                "state",
                "pdf_content",
                "pdf_filename",
                "pdf_sha256",
                "generated_at",
                "signed_artifact_id",
                "company_id",
            }.intersection(values):
                raise AccessError(_("Sample output fields are assigned by the system."))
            document = (
                self.env["l10n_cl.electronic.document"]
                .browse(values.get("document_id"))
                .exists()
            )
            if len(document) != 1:
                raise ValidationError(_("Select one existing electronic document."))
            if document.company_id not in self.env.companies:
                raise AccessError(_("You cannot create samples for this company."))
            if document.document_code not in self._supported_document_codes():
                raise UserError(
                    _("Printed samples are not yet supported for this DTE type.")
                )
            if document.preparation_state not in self._printable_states(
                document.document_code
            ):
                raise ValidationError(
                    _("A print sample requires a prepared and signed DTE.")
                )
            artifacts = document._get_signed_artifact()
            if len(artifacts) != 1:
                raise ValidationError(
                    _("The DTE must have exactly one signed XML evidence artifact.")
                )
            artifact = artifacts
            artifact.action_verify_integrity()
            values.update(
                {
                    "name": values.get("name") or document.name,
                    "company_id": document.company_id.id,
                    "signed_artifact_id": artifact.id,
                }
            )
            normalized.append(values)
        return super().create(normalized)

    def write(self, vals):
        self._check_manager()
        if self.filtered(lambda sample: sample.state == "generated"):
            raise AccessError(_("A generated print sample is immutable."))
        protected = {
            "state",
            "pdf_content",
            "pdf_filename",
            "pdf_sha256",
            "generated_at",
            "signed_artifact_id",
            "company_id",
            "document_id",
        }
        if protected.intersection(vals):
            raise AccessError(_("Sample output fields can only be set by its action."))
        return super().write(vals)

    def unlink(self):
        self._check_manager()
        if self.filtered(lambda sample: sample.state == "generated"):
            raise AccessError(_("A generated print sample cannot be deleted."))
        return super().unlink()

    def _check_manager(self):
        if not self.env.user.has_group("l10n_cl_dte_core.group_dte_manager"):
            raise AccessError(_("Only a DTE manager can manage print samples."))

    def _get_signed_xml(self):
        self.ensure_one()
        artifact = self.signed_artifact_id
        if artifact.document_id != self.document_id or artifact.role != "signed_xml":
            raise ValidationError(_("The signed XML evidence does not match the DTE."))
        artifact.action_verify_integrity()
        try:
            content = base64.b64decode(artifact.content, validate=True)
        except (ValueError, TypeError) as error:
            raise ValidationError(_("The signed XML artifact is invalid.")) from error
        if self.document_code in {"39", "41"}:
            composer = self.env["l10n_cl.electronic.submission"]._get_document_validator(
                self.document_code
            )
        elif self.document_code in {"61", "56"}:
            composer = NoteXmlComposer()
        else:
            composer = DteXmlComposer()
        composer.validate_document(content)
        _check_signed_identity(content, self.document_code, self.folio)
        return content

    def action_print_thermal(self):
        """Derive an 80 mm receipt from signed evidence without changing the sample."""
        self.ensure_one()
        self._check_manager()
        if self.document_code not in {"39", "41"}:
            raise UserError(_("Thermal printing supports only boletas 39 and 41."))
        self._get_signed_xml()
        return self.env.ref("l10n_cl_dte_report.action_boleta_receipt").report_action(
            self
        )

    @api.model
    def _supported_document_codes(self):
        """Return the DTE codes that can have a print sample."""
        return _SUPPORTED_CODES

    @api.model
    def _printable_states(self, document_code):
        """Return the preparation states in which a DTE can have a print sample."""
        return {"queued"}

    def _print_report_action(self, document_code):
        """Return the report action that renders the sample of a DTE code."""
        return self.env.ref("l10n_cl_dte_report.action_dte_print_sample")

    def action_generate_pdf(self):
        self.ensure_one()
        self._check_manager()
        if self.state != "draft":
            raise UserError(_("This print sample has already been generated."))
        self._get_signed_xml()
        move = self._get_fiscal_print_move()
        if move:
            pdf = move._get_fiscal_dte_pdf_data()["content"]
            copies = 2 if move._dte_print_has_transferable_copy() else 1
        else:
            report = self._print_report_action(self.document_code)
            pdf, _content_type = self.env["ir.actions.report"]._render_qweb_pdf(
                report.id, res_ids=self.ids
            )
            copies = 1
        if not pdf.startswith(b"%PDF"):
            raise ValidationError(_("The DTE print report did not produce a PDF."))
        if len(PdfReader(BytesIO(pdf)).pages) != copies:
            raise ValidationError(
                _("Each copy of a DTE print sample must fit on exactly one page.")
            )
        super().write(
            {
                "state": "generated",
                "pdf_content": base64.b64encode(pdf),
                "pdf_filename": f"dte-{self.document_code}-{self.folio}.pdf",
                "pdf_sha256": hashlib.sha256(pdf).hexdigest(),
                "generated_at": fields.Datetime.now(),
            }
        )
        return True

    def _get_fiscal_print_move(self):
        """Return the invoice or note whose fiscal print is this sample.

        Return an empty recordset for DTE types with their own sample print.
        The summary print is never a fallback for an invoice or a note.
        """
        self.ensure_one()
        move = self.env["account.move"]
        if self.document_code not in _FISCAL_PRINT_CODES:
            return move
        move = self.document_id.source_move_id
        if (
            not move.dte_fiscal_print_ready
            or move._get_signed_dte_print_document() != self.document_id
            or self.document_id._get_signed_artifact() != self.signed_artifact_id
        ):
            raise UserError(
                _(
                    "The print sample of this DTE is the fiscal print of its "
                    "posted invoice or note, signed with the same XML, and it "
                    "is not available."
                )
            )
        return move

    def action_download_pdf(self):
        self.ensure_one()
        self._check_manager()
        if self.state != "generated" or not self.pdf_content:
            raise UserError(_("Generate the print sample before downloading it."))
        return {
            "type": "ir.actions.act_url",
            "url": (
                f"/web/content/{self._name}/{self.id}/pdf_content/"
                f"{self.pdf_filename}?download=true"
            ),
            "target": "self",
        }


def _check_signed_identity(signed_xml, document_code, folio):
    """Refuse signed XML whose IdDoc names another DTE type or folio."""
    root = safe_fromstring(signed_xml)
    namespace = {"sii": "http://www.sii.cl/SiiDte"}
    header = root.find("sii:Documento/sii:Encabezado/sii:IdDoc", namespace)
    if header is None or (
        header.findtext("sii:TipoDTE", namespaces=namespace) != document_code
        or header.findtext("sii:Folio", namespaces=namespace) != str(folio)
    ):
        raise ValidationError(_("The signed XML identity does not match the DTE."))


def _extract_ted_bytes(signed_xml):
    """Return the literal TED bytes so the barcode never reserializes the DTE."""
    try:
        root = safe_fromstring(signed_xml)
    except (etree.XMLSyntaxError, ValueError) as error:
        raise ValidationError(_("The signed DTE XML is malformed.")) from error
    if etree.QName(root).localname != "DTE":
        raise ValidationError(_("The signed XML root must be a DTE."))
    starts = list(re.finditer(rb"<(?:[\w.-]+:)?TED(?:\s[^>]*)?>", signed_xml))
    ends = list(re.finditer(rb"</(?:[\w.-]+:)?TED\s*>", signed_xml))
    if len(starts) != 1 or len(ends) != 1 or ends[0].start() <= starts[0].start():
        raise ValidationError(_("The signed DTE must contain exactly one TED."))
    return signed_xml[starts[0].start() : ends[0].end()]
