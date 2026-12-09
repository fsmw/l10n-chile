# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import re
from decimal import Decimal, ROUND_HALF_UP

from odoo import _, api, fields, models, tools
from odoo.exceptions import UserError

from odoo.addons.l10n_cl_dte_core.tools.xml_safety import safe_fromstring

from ..report.dte_document_report import render_ted_barcode
from .report_sample import _extract_ted_bytes


class AccountMove(models.Model):
    _inherit = "account.move"

    dte_fiscal_print_required = fields.Boolean(
        compute="_compute_dte_fiscal_print"
    )
    dte_fiscal_print_ready = fields.Boolean(compute="_compute_dte_fiscal_print")

    @api.depends(
        "state",
        "move_type",
        "country_code",
        "l10n_latam_use_documents",
        "l10n_latam_document_type_id",
        "dte_document_ids",
        "dte_document_ids.fiscal_state",
        "dte_document_ids.preparation_state",
        "dte_document_ids.artifact_ids",
    )
    def _compute_dte_fiscal_print(self):
        for move in self:
            code = move.l10n_latam_document_type_id.code
            move.dte_fiscal_print_required = bool(
                move.sudo().dte_document_ids
                or (
                    move.country_code == "CL"
                    and move.l10n_latam_use_documents
                    and (
                        move.move_type in ("out_invoice", "out_refund", "out_receipt")
                        or (move.move_type == "in_invoice" and code in ("43", "46"))
                    )
                )
            )
            move.dte_fiscal_print_ready = bool(
                move.dte_fiscal_print_required
                and move.state == "posted"
                and move._get_signed_dte_print_document()
            )

    def _get_signed_dte_print_document(self):
        """Return the signed DTE used to create the fiscal print."""
        self.ensure_one()
        document = self.sudo().dte_document_ids[:1]
        if (
            document
            and document.preparation_state in ("signed", "queued")
            and document.artifact_ids.filtered(
                lambda artifact: artifact.role == "signed_xml"
            )
        ):
            return document
        return self.env["l10n_cl.electronic.document"]

    def _check_fiscal_print(self):
        self.check_access("read")
        for move in self:
            if not move.dte_fiscal_print_ready:
                raise UserError(
                    _("Only a signed DTE can be printed.")
                )

    def _dte_print_has_transferable_copy(self):
        self.ensure_one()
        return self._get_signed_dte_print_document().document_code in {
            "33", "34", "43", "46"
        }

    def action_print_pdf(self):
        self.ensure_one()
        if not self.dte_fiscal_print_required:
            return super().action_print_pdf()
        self._check_fiscal_print()
        return self.env.ref(
            "l10n_cl_dte_report.action_fiscal_invoice_pdf"
        ).report_action(self, config=False)

    def _get_fiscal_dte_pdf_data(self):
        """Render the fiscal DTE copy and, when required, its cedible copy."""
        self.ensure_one()
        self._check_fiscal_print()
        report = self.env.ref("l10n_cl_dte_report.action_fiscal_invoice_pdf")
        content, _output_type = self.env["ir.actions.report"]._render_qweb_pdf(
            report.report_name, self.ids
        )
        return {
            "filename": "DTE-%s.pdf" % self.name.replace("/", "_"),
            "filetype": "application/pdf",
            "content": content,
        }

    def action_invoice_download_pdf(self):
        self.ensure_one()
        if self.dte_fiscal_print_ready:
            return self.action_print_pdf()
        return super().action_invoice_download_pdf()

    def preview_invoice(self):
        self.ensure_one()
        if self.dte_fiscal_print_ready:
            return self.action_print_pdf()
        return super().preview_invoice()

    def _get_invoice_legal_documents(self, filetype, allow_fallback=False):
        self.ensure_one()
        if filetype == "pdf" and self.dte_fiscal_print_ready:
            return self._get_fiscal_dte_pdf_data()
        return super()._get_invoice_legal_documents(
            filetype, allow_fallback=allow_fallback
        )

    def _get_invoice_legal_documents_all(self, allow_fallback=False):
        self.ensure_one()
        documents = super()._get_invoice_legal_documents_all(
            allow_fallback=allow_fallback
        )
        if self.dte_fiscal_print_ready and self.invoice_pdf_report_id:
            original_pdf_name = self.invoice_pdf_report_id.name
            fiscal_pdf = self._get_fiscal_dte_pdf_data()
            documents = [
                fiscal_pdf if document["filename"] == original_pdf_name else document
                for document in documents
            ]
        return documents

    def _l10n_cl_normalize_currency_name(self, currency_name):
        """Return an ISO currency code normalized for the Chilean report."""
        return (currency_name or "").strip().upper()

    def _format_length(self, value, length):
        """Limit a displayed identifier, as expected by the Chilean invoice report."""
        return str(value or "")[:length]

    def _dte_report_format_amount(self, amount, currency):
        precision = 0 if currency.name == "CLP" else 2
        rounded = Decimal(str(amount or 0)).quantize(
            Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP
        )
        value = format(rounded, ",.{0}f".format(precision)).translate(
            str.maketrans({",": ".", ".": ","})
        )
        symbol = currency.symbol or currency.name
        if currency.position == "before":
            return "%s %s" % (symbol, value)
        return "%s %s" % (value, symbol)

    def _dte_report_show_customer(self):
        self.ensure_one()
        document = self._get_signed_dte_print_document()
        if document.document_code not in {"39", "41"}:
            return True
        partner = self.partner_id
        if not partner:
            return False
        for vat in (partner.vat, partner.commercial_partner_id.vat):
            normalized = re.sub(r"[^0-9K]", "", (vat or "").upper())
            if normalized in {"66666666", "666666666"}:
                return False
        return True

    def _get_dte_fiscal_report_data(self):
        self.ensure_one()
        move = self.with_company(self.company_id).with_context(lang="es_CL")
        document = move._get_signed_dte_print_document()
        values = move._get_dte_print_values()
        amounts = move._l10n_cl_get_amounts()
        amounts.update(values.get("signed_amounts", {}))
        currency = amounts["main_currency"]
        company = move.company_id
        partner = move.partner_id
        code = document.document_code
        show_customer = move._dte_report_show_customer()
        payment_means = ""
        if code in {"33", "34", "39", "41", "110"} and hasattr(
            move, "_l10n_cl_get_payment_means_label"
        ):
            payment_means = move._l10n_cl_get_payment_means_label() or ""
        lines = []
        discount_total = 0
        for line in move.invoice_line_ids.sorted("sequence"):
            if line.display_type in {"line_section", "line_note"}:
                lines.append(
                    {"kind": line.display_type, "description": line.name or ""}
                )
                continue
            line_values = line._l10n_cl_get_line_amounts()
            discount_total += line_values.get("total_discount", 0)
            quantity = format(
                Decimal(str(line.quantity)).normalize(), "f"
            ).replace(".", ",")
            description = line.name or line.product_id.display_name or ""
            product = line.product_id.with_context(lang=partner.lang or "es_CL")
            first_line, separator, remainder = description.partition("\n")
            headings = {product.display_name, product.name}
            if product.default_code:
                headings.add("[%s] %s" % (product.default_code, product.name))
            if first_line.strip() in headings:
                description = (
                    remainder.strip()
                    if separator and remainder.strip()
                    else product.name
                )
            lines.append(
                {
                    "kind": "product",
                    "description": description,
                    "quantity": quantity,
                    "unit_price": move._dte_report_format_amount(
                        line_values["price_item_document"], currency
                    ),
                    "discount_percent": ("%g" % line.discount).replace(".", ","),
                    "discount": move._dte_report_format_amount(
                        line_values.get("total_discount", 0), currency
                    ),
                    "subtotal": move._dte_report_format_amount(
                        line_values["price_line_document"], currency
                    ),
                }
            )
        discounts = amounts.get("global_discounts", [])
        discount_total += sum(
            item.get("global_discount_main_value", 0) for item in discounts
        )
        totals = []
        if amounts.get("subtotal_amount_taxable"):
            totals.append(
                (
                    "TOTAL NETO",
                    move._dte_report_format_amount(
                        amounts["subtotal_amount_taxable"], currency
                    ),
                )
            )
        if amounts.get("vat_amount"):
            totals.append(
                (
                    "I.V.A. %s%%" % amounts.get("vat_percent", ""),
                    move._dte_report_format_amount(amounts["vat_amount"], currency),
                )
            )
        if amounts.get("subtotal_amount_exempt") or code in {"34", "41"}:
            totals.append(
                (
                    "TOTAL EXENTO",
                    move._dte_report_format_amount(
                        amounts.get("subtotal_amount_exempt", 0), currency
                    ),
                )
            )
        if hasattr(move, "_l10n_cl_get_withholdings"):
            for withholding in move._l10n_cl_get_withholdings():
                totals.append(
                    (
                        withholding["tax_name"],
                        move._dte_report_format_amount(
                            withholding.get("tax_amount_currency")
                            if code in {"110", "111", "112"}
                            else withholding.get("tax_amount", 0),
                            currency,
                        ),
                    )
                )
        if code == "43":
            for label, amount in values["liquidation_charges"]:
                if amount:
                    totals.append((label, move._dte_report_format_amount(-amount, currency)))
        else:
            totals.append(
                (
                    "TOTAL DESCUENTOS",
                    move._dte_report_format_amount(discount_total, currency),
                )
            )
        totals.append(
            (
                "TOTAL",
                move._dte_report_format_amount(amounts["total_amount"], currency),
            )
        )
        references = values.get("signed_references", [])
        if not references and "l10n_cl_reference_ids" in move._fields:
            for reference in move.l10n_cl_reference_ids:
                references.append(
                    {
                        "type": reference.l10n_cl_reference_doc_type_id.name or "",
                        "folio": reference.origin_doc_number or "",
                        "date": reference.date.strftime("%d/%m/%Y")
                        if reference.date
                        else "",
                        "code": reference.reference_doc_code or "",
                        "reason": reference.reason or "",
                    }
                )
        export_data = []
        if code in {"110", "111", "112"}:
            export_data.append(("MONEDA", currency.name))
            if amounts.get("second_currency"):
                export_data.append(
                    ("PARIDAD CLP", str(amounts["second_currency"].get("rate", "")))
                )
            if move.invoice_incoterm_id:
                export_data.append(("INCOTERM", move.invoice_incoterm_id.code))
            for field, label in (
                ("l10n_cl_port_origin_id", "PUERTO DE EMBARQUE"),
                ("l10n_cl_port_destination_id", "PUERTO DE DESEMBARQUE"),
                ("l10n_cl_customs_quantity_of_packages", "BULTOS"),
            ):
                if field in move._fields and move[field]:
                    value = move[field]
                    export_data.append(
                        (
                            label,
                            value.display_name
                            if hasattr(value, "display_name")
                            else str(value),
                        )
                    )
        company_partner = company.partner_id
        company_vat = (
            company_partner._format_dotted_vat_cl(company.vat)
            if company.vat and hasattr(company_partner, "_format_dotted_vat_cl")
            else company.vat or ""
        )
        office = values.get("regional_office") or ""
        logo = company.logo if not company.uses_default_logo else False
        if isinstance(logo, bytes):
            logo = logo.decode("ascii")
        note = tools.html2plaintext(move.narration or "").strip()
        compact = (
            len(lines) <= 5
            and sum(len(line["description"]) for line in lines) <= 350
            and len(references) <= 1
            and len(note) <= 160
        )
        return {
            "code": code,
            "title": {
                "33": "FACTURA ELECTRÓNICA",
                "34": "FACTURA NO AFECTA O EXENTA ELECTRÓNICA",
                "39": "BOLETA ELECTRÓNICA",
                "41": "BOLETA NO AFECTA O EXENTA ELECTRÓNICA",
                "43": "LIQUIDACIÓN FACTURA ELECTRÓNICA",
                "46": "FACTURA DE COMPRA ELECTRÓNICA",
                "56": "NOTA DE DÉBITO ELECTRÓNICA",
                "61": "NOTA DE CRÉDITO ELECTRÓNICA",
                "110": "FACTURA DE EXPORTACIÓN ELECTRÓNICA",
                "111": "NOTA DE DÉBITO DE EXPORTACIÓN ELECTRÓNICA",
                "112": "NOTA DE CRÉDITO DE EXPORTACIÓN ELECTRÓNICA",
            }.get(code, move.l10n_latam_document_type_id.name.upper()),
            "folio": str(values["folio"]),
            "company": company.name.upper(),
            "rut": company_vat,
            "activity": getattr(company, "l10n_cl_activity_description", "")
            or getattr(company_partner, "l10n_cl_activity_description", "")
            or values.get("issuer_activity")
            or "",
            "office": office,
            "address": ", ".join(
                filter(None, [company.street, company.street2, company.city])
            ),
            "email": company.email or "",
            "phone": company.phone or "",
            "logo": logo,
            "show_customer": show_customer,
            "customer": (partner.commercial_partner_id.name or partner.name or "")
            if show_customer
            else "",
            "customer_rut": (values.get("receiver_vat") or partner.vat or "")
            if show_customer
            else "",
            "customer_activity": (
                values.get("receiver_activity")
                or getattr(partner, "l10n_cl_activity_description", "")
                or getattr(
                    partner.commercial_partner_id,
                    "l10n_cl_activity_description",
                    "",
                )
                or ""
            )
            if show_customer
            else "",
            "customer_address": ", ".join(
                filter(None, [partner.street, partner.street2])
            )
            if show_customer
            else "",
            "customer_city": (partner.city or "") if show_customer else "",
            "date": move.invoice_date.strftime("%d/%m/%Y")
            if move.invoice_date
            else "",
            "due_date": move.invoice_date_due.strftime("%d/%m/%Y")
            if move.invoice_date_due
            else "",
            "payment": payment_means
            or (
                move.preferred_payment_method_line_id.display_name
                if code in {"33", "34", "39", "41", "110"}
                and move.preferred_payment_method_line_id
                else ""
            ),
            "payment_label": "Medio de pago" if payment_means else "Forma de pago",
            "origin": move.invoice_origin or "",
            "is_receipt": code in {"39", "41"},
            "seller": move.invoice_user_id.name or ""
            if code in {"39", "41"}
            else "",
            "lines": lines,
            "has_discount": any(move.invoice_line_ids.mapped("discount")),
            "references": references,
            "totals": totals,
            "export_data": export_data,
            "note": note,
            "words": currency.with_context(lang="es_CL").amount_to_text(
                amounts["total_amount"]
            ),
            "stamp": values.get("barcode"),
            "resolution": values.get("resolution_number") or "",
            "resolution_date": values.get("resolution_year") or "",
            "copies": ["original", "cedible"]
            if code in {"33", "34", "43", "46"}
            else ["original"],
            "draft": False,
            "compact": compact,
        }

    def _get_dte_print_document(self):
        """Return the issued DTE whose signed TED this invoice must print."""
        self.ensure_one()
        return self._get_signed_dte_print_document()

    @api.model
    def _purchase_credit_print_values(self, payload):
        """Use fiscal amounts and references from the buyer-issued credit note."""
        ns = {"s": "http://www.sii.cl/SiiDte"}
        totals = payload.find("s:Encabezado/s:Totales", ns)
        return {
            "signed_amounts": {
                key: int(totals.findtext("s:" + tag, default="0", namespaces=ns))
                for key, tag in (("subtotal_amount_taxable", "MntNeto"),
                                 ("subtotal_amount_exempt", "MntExe"),
                                 ("vat_amount", "IVA"), ("total_amount", "MntTotal"))
            },
            "signed_references": self._signed_print_references(payload),
        }

    @api.model
    def _signed_print_references(self, payload):
        """Return the ``Referencia`` rows of a signed DTE for its print.

        The SII Manual de Muestras Impresas asks for the referenced document
        name in words, its folio, date and reason; an unknown code prints as is.
        """
        ns = {"s": "http://www.sii.cl/SiiDte"}
        references = []
        for ref in payload.findall("s:Referencia", ns):
            code = ref.findtext("s:TpoDocRef", default="", namespaces=ns)
            date = fields.Date.to_date(ref.findtext("s:FchRef", namespaces=ns))
            references.append(
                {
                    "type": self._reference_document_type_name(code),
                    "folio": ref.findtext("s:FolioRef", namespaces=ns),
                    "date": date.strftime("%d/%m/%Y"),
                    "code": ref.findtext("s:CodRef", default="", namespaces=ns),
                    "reason": ref.findtext("s:RazonRef", default="", namespaces=ns),
                }
            )
        return references

    @api.model
    def _reference_document_type_name(self, code):
        document_type = self.env["l10n_latam.document.type"].search(
            [("code", "=", code), ("country_id.code", "=", "CL")], limit=1
        )
        return document_type.name or code

    @api.model
    def _liquidation_print_values(self, payload):
        values = self._purchase_credit_print_values(payload)
        ns = {"s": "http://www.sii.cl/SiiDte"}
        totals = payload.find("s:Encabezado/s:Totales", ns)
        values["signed_amounts"]["vat_percent"] = "%g" % Decimal(
            totals.findtext("s:TasaIVA", default="0", namespaces=ns)
        )
        values["liquidation_charges"] = [
            (label, int(totals.findtext("s:Comisiones/s:" + tag, default="0", namespaces=ns)))
            for label, tag in (
                (self.env._("Net commissions and charges"), "ValComNeto"),
                (self.env._("Exempt commissions and charges"), "ValComExe"),
                (self.env._("VAT on commissions and charges"), "ValComIVA"),
            )
        ]
        return values

    def _get_dte_print_values(self):
        """Values for the SII stamp block; empty when no DTE was signed."""
        self.ensure_one()
        document = self._get_dte_print_document()
        if not document:
            return {}
        artifact = document._get_signed_artifact()
        artifact.action_verify_integrity()
        signed = base64.b64decode(
            artifact.with_context(bin_size=False).content, validate=True
        )
        root = safe_fromstring(signed)
        namespace = {"sii": "http://www.sii.cl/SiiDte"}
        header = root.find("sii:Documento/sii:Encabezado", namespace)
        if header is None:
            header = root.find("sii:Exportaciones/sii:Encabezado", namespace)
        if header is None:
            header = root.find(".//sii:Encabezado", namespace)
        company = self.company_id.sudo()
        issuer_activity = (
            header.findtext("sii:Emisor/sii:GiroEmis", namespaces=namespace)
            or header.findtext("sii:Emisor/sii:GiroEmisor", namespaces=namespace)
            if header is not None
            else None
        )
        receiver_activity = (
            header.findtext("sii:Receptor/sii:GiroRecep", namespaces=namespace)
            if header is not None
            else None
        )
        receiver_vat = (
            header.findtext("sii:Receptor/sii:RUTRecep", namespaces=namespace)
            if header is not None
            else None
        )
        resolution_date = (
            company.dte_certification_resolution_date
            if document.sii_environment == "certification"
            else company.dte_sii_resolution_date
        )
        return {
            "folio": document.folio,
            "signed_references": (
                self._signed_print_references(header.getparent())
                if header is not None
                else []
            ),
            **(self._liquidation_print_values(header.getparent()) if document.document_code == "43" else {}),
            **(self._purchase_credit_print_values(header.getparent())
               if document.document_code in {"56", "61"}
               and document.note_root_document_id.document_code == "46" else {}),
            "barcode": render_ted_barcode(_extract_ted_bytes(signed)),
            "resolution_number": (
                "0"
                if document.sii_environment == "certification"
                else company.dte_sii_resolution_number or "0"
            ),
            "resolution_year": resolution_date.year if resolution_date else "",
            "is_demo": document.sii_environment == "demo",
            "issuer_activity": issuer_activity or company.partner_id.industry_id.name,
            "receiver_activity": receiver_activity or self.partner_id.industry_id.name,
            "receiver_vat": receiver_vat or self.partner_id.vat,
            "regional_office": dict(
                company._fields["dte_sii_regional_office"]._description_selection(
                    company.env
                )
            ).get(company.dte_sii_regional_office),
        }
