# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import hashlib
import json
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from odoo import _, fields
from odoo.exceptions import ValidationError

from .dte_wire_format import format_uom


class InvoiceSnapshotService:
    """Build immutable fiscal input from a posted Chilean invoice."""

    # This adapter serializes DTE_v10 invoices. Boletas (39/41) have a separate
    # SII format and lifecycle and must not enter this pipeline.
    SUPPORTED_DOCUMENT_CODES = frozenset({"33", "34"})
    # SII additional taxes charged on top of VAT (ILA, meat and flour, ...).
    # Withholdings that reduce the total (code 15 and others) are not issued here.
    ADDITIONAL_TAX_CODES = frozenset({17, 18, 19, 23, 24, 25, 26, 27, 271})
    VAT_RATE = Decimal("19")

    def validate_invoice_source(self, move, document_code):
        """Validate source and fiscal master data before reserving a folio."""
        move.ensure_one()
        document_code = str(document_code)
        self._validate_invoice(move, document_code)
        if document_code == "33":
            self._validate_vat_amount(move)

    def _validate_vat_amount(self, move):
        """Formato DTE field 112: IVA equals the net amount times the VAT rate.

        SII accepts a DTE whose IVA differs and requires a credit or debit
        note to correct it, so the difference is refused before the folio.
        Only per-line tax rounding on a peso invoice is refused: there the
        fix is a setting. Odoo can also differ by a peso when rounding
        globally (tax-included or decimal prices, other currencies) because
        it computes VAT on unrounded bases; that is left to the issuer.
        """
        company = move.company_id
        if (
            company.tax_calculation_rounding_method != "round_per_line"
            or move.currency_id != company.currency_id
        ):
            return
        lines = move.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        taxable_net = sum(
            (
                self._decimal(-line.balance)
                for line in lines
                if self._line_taxes(line.tax_ids)[0]
            ),
            Decimal(0),
        )
        if not taxable_net:
            return
        additional = sum(
            (Decimal(item["amount"]) for item in self._additional_taxes(move)),
            Decimal(0),
        )
        vat = self._decimal(move.amount_tax_signed) - additional
        expected = (taxable_net * self.VAT_RATE / 100).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
        if vat != expected:
            raise ValidationError(
                _(
                    "The invoice VAT %(vat)s differs from %(expected)s, the taxable "
                    "net amount times the VAT rate that SII requires. This happens "
                    "when taxes are rounded per line: set the tax rounding method "
                    "to Round Globally, reset the invoice to draft and post it "
                    "again."
                )
                % {"vat": int(vat), "expected": int(expected)}
            )

    def capture_invoice(self, move, caf_authorization, folio_number, document_code):
        """Return a serializable snapshot for the selected document type."""
        move.ensure_one()
        caf_authorization.ensure_one()
        document_code = str(document_code)
        company, activity_code = self._validate_invoice(move, document_code)
        self._validate_caf(caf_authorization, company, folio_number, document_code)
        folio_number = int(folio_number)
        invoice_lines = move.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        # Negative lines are global discounts (DscRcgGlobal), not details.
        discount_lines = invoice_lines.filtered(lambda line: line.price_subtotal < 0)
        line_snapshots, taxable_net, exempt_net = self._snapshot_lines(
            invoice_lines - discount_lines
        )
        global_discounts, taxable_discount, exempt_discount = self._global_discounts(
            discount_lines
        )
        taxable_net -= taxable_discount
        exempt_net -= exempt_discount
        if taxable_net < 0 or exempt_net < 0:
            raise ValidationError(
                _("Global discounts cannot exceed the lines they discount.")
            )
        # Amounts come from the company-currency (CLP) side of the entry, so
        # an invoice in another currency is issued in pesos.
        net_total = self._integer_amount(
            move.amount_untaxed_signed, "invoice untaxed amount"
        )
        additional_taxes = self._additional_taxes(move)
        vat_total = self._integer_amount(
            move.amount_tax_signed, "invoice tax amount"
        ) - sum(Decimal(item["amount"]) for item in additional_taxes)
        total = self._integer_amount(move.amount_total_signed, "invoice total")
        if taxable_net + exempt_net != net_total:
            raise ValidationError(
                _("Invoice lines do not reconcile to the posted untaxed amount.")
            )
        if document_code in {"34", "41"} and taxable_net:
            raise ValidationError(
                _("DTE type %(code)s must contain only exempt lines.")
                % {"code": document_code}
            )
        if taxable_net and not vat_total:
            raise ValidationError(_("The taxable invoice has no posted VAT amount."))

        current_timestamp = self._chile_timestamp()
        certification = self._is_certification_draft(move, document_code)
        return {
            "company_id": company.id,
            "document_code": document_code,
            "folio": folio_number,
            "certification": certification,
            "issue_date": fields.Date.to_date(move.invoice_date).isoformat(),
            "document_timestamp": current_timestamp,
            "ted_timestamp": current_timestamp,
            "issuer": self._partner_snapshot(
                company.partner_id,
                activity=company.l10n_cl_activity_description,
                activity_code=activity_code,
            ),
            "receiver": self._partner_snapshot(move.partner_id.commercial_partner_id),
            "totals": {
                "net": str(int(taxable_net)) if taxable_net else None,
                "exempt": str(int(exempt_net)) if exempt_net else None,
                "vat_rate": "19" if taxable_net else None,
                "vat": str(int(vat_total)) if taxable_net else None,
                "additional_taxes": additional_taxes,
                "total": str(int(total)),
            },
            "lines": line_snapshots,
            "global_discounts": global_discounts,
            "other_currency": self._other_currency(move, additional_taxes),
        }

    def _validate_invoice(self, move, document_code):
        if document_code not in self.SUPPORTED_DOCUMENT_CODES:
            raise ValidationError(
                _("DTE type %(code)s is not supported by this issuance flow.")
                % {"code": document_code}
            )
        certification = self._is_certification_draft(move, document_code)
        if (move.state != "posted" and not certification) or (
            move.move_type != "out_invoice"
        ):
            raise ValidationError(
                _(
                    "A DTE can only be created from a posted customer invoice "
                    "or a generated certification draft."
                )
            )
        if move.l10n_latam_document_type_id.code != document_code:
            raise ValidationError(
                _("The selected DTE type does not match the accounting document.")
            )
        company = move.company_id
        if company.partner_id.country_id.code != "CL":
            raise ValidationError(_("The issuing company must be registered in Chile."))
        if move.currency_id != company.currency_id and not (
            move.currency_id.l10n_cl_short_name
        ):
            raise ValidationError(
                _(
                    "Set the SII short name of currency %(currency)s before "
                    "issuing an invoice in that currency."
                )
                % {"currency": move.currency_id.name}
            )
        if not move.invoice_date:
            raise ValidationError(_("The invoice must have an issue date."))
        errors = self._fiscal_master_data_errors(move, document_code)
        if errors:
            raise ValidationError(
                _("Complete the required fiscal data before issuing the DTE:\n%s")
                % "\n".join(f"• {error}" for error in errors)
            )
        activity_code = company.dte_sii_activity_code.strip()
        return company, activity_code

    @staticmethod
    def _is_certification_draft(move, document_code):
        if "dte_certification_run_line_id" not in move._fields:
            return False
        line = move.dte_certification_run_line_id
        return bool(
            line
            and line.move_id == move
            and line.generation_state == "generated"
            and line.document_code == str(document_code)
            and line.source_digest == line.run_id.set_digest
            and line.snapshot_digest
            == hashlib.sha256(
                json.dumps(
                    line.snapshot,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            and line.move_digest == line._digest_move(move)
            and line.run_id.company_id == move.company_id
            and move.company_id.dte_sii_environment == "certification"
        )

    def _validate_caf(self, caf_authorization, company, folio_number, document_code):
        if caf_authorization.company_id != company:
            raise ValidationError(_("The CAF and invoice companies do not match."))
        if caf_authorization.document_code != document_code:
            raise ValidationError(
                _("The CAF does not match the selected DTE document type.")
            )
        caf_model = company.env["l10n_cl.caf.authorization"]
        company_vat = caf_model._normalize_vat(company.partner_id.vat)
        caf_vat = caf_model._normalize_vat(caf_authorization.issuer_vat)
        if not caf_model._is_valid_vat(company_vat) or company_vat != caf_vat:
            raise ValidationError(
                _("The company RUT no longer matches the selected CAF issuer.")
            )
        folio_number = int(folio_number)
        if (
            not caf_authorization.folio_start
            <= folio_number
            <= caf_authorization.folio_end
        ):
            raise ValidationError(_("The folio is outside the CAF range."))

    def _fiscal_master_data_errors(self, move, document_code):
        return self.fiscal_master_data_errors(
            move.company_id, move.partner_id, document_code
        )

    def issuer_master_data_errors(self, company):
        """Return the missing fiscal data of the issuing company."""
        caf_model = company.env["l10n_cl.caf.authorization"]
        errors = []
        issuer = company.partner_id
        issuer_vat = caf_model._normalize_vat(issuer.vat)
        if not caf_model._is_valid_vat(issuer_vat):
            errors.append(_("Company: enter a valid Chilean RUT."))
        if not (issuer.name or "").strip():
            errors.append(_("Company: enter the legal name."))
        if not (issuer.l10n_cl_activity_description or "").strip():
            errors.append(_("Company: enter the SII economic activity."))
        activity_code = (company.dte_sii_activity_code or "").strip()
        if not activity_code.isdigit() or int(activity_code or "0") <= 0:
            errors.append(_("Company: enter a valid SII activity code."))
        if not " ".join(
            part.strip() for part in (issuer.street, issuer.street2) if part
        ):
            errors.append(_("Company: enter the DTE origin address."))
        if not (issuer.city or "").strip():
            errors.append(_("Company: enter the DTE origin commune."))
        return errors

    def fiscal_master_data_errors(self, company, partner, document_code):
        """Validate the fiscal parties before an invoice or folio is created."""
        caf_model = company.env["l10n_cl.caf.authorization"]
        errors = self.issuer_master_data_errors(company)
        receiver = partner.commercial_partner_id
        receiver_vat = caf_model._normalize_vat(receiver.vat)
        if not caf_model._is_valid_vat(receiver_vat):
            errors.append(_("Customer: enter a valid Chilean RUT."))
        if not (receiver.name or "").strip():
            errors.append(_("Customer: enter a name for the DTE recipient."))
        if not " ".join(
            part.strip() for part in (receiver.street, receiver.street2) if part
        ):
            errors.append(_("Customer: enter the DTE delivery/service address."))
        if not (receiver.city or "").strip():
            errors.append(_("Customer: enter the DTE recipient commune."))
        if document_code in {"33", "34"} and receiver_vat == "666666666":
            errors.append(
                _(
                    "DTE types 33 and 34 require an identified recipient; "
                    "use the applicable boleta type for an anonymous final consumer."
                )
            )
        return errors

    def _snapshot_lines(self, invoice_lines):
        if not invoice_lines:
            raise ValidationError(_("The invoice needs at least one product line."))
        if len(invoice_lines) > 60:
            raise ValidationError(_("A DTE supports at most 60 detail lines."))

        line_snapshots = []
        uom_xml_ids = invoice_lines.product_uom_id.get_external_id()
        taxable_net = Decimal("0")
        exempt_net = Decimal("0")
        for line in invoice_lines:
            taxable, additional_code = self._line_taxes(line.tax_ids)
            subtotal, unit_price = self._line_clp_amounts(line)
            if taxable:
                taxable_net += subtotal
            else:
                exempt_net += subtotal
            item_name = (line.product_id.name or line.name or "").strip()
            detail_description = (line.name or item_name).strip()
            if not item_name or len(item_name) > 80:
                raise ValidationError(
                    _(
                        "Each invoice product name must contain between 1 and 80 "
                        "characters."
                    )
                )
            if len(detail_description) > 1000:
                raise ValidationError(
                    _("Invoice line descriptions cannot exceed 1000 characters.")
                )
            line_snapshots.append(
                {
                    "name": item_name,
                    "description": detail_description,
                    "quantity": self._decimal_text(line.quantity),
                    "uom": format_uom(
                        uom_xml_ids.get(line.product_uom_id.id),
                        line.product_uom_id.name,
                    ),
                    "unit_price": unit_price,
                    "discount_percent": self._decimal_text(line.discount)
                    if line.discount
                    else None,
                    "subtotal": str(int(subtotal)),
                    "exempt": not taxable,
                    "additional_tax_code": additional_code,
                }
            )

        return line_snapshots, taxable_net, exempt_net

    def _global_discounts(self, discount_lines):
        """Return SII global discounts and their taxable and exempt totals."""
        if len(discount_lines) > 20:
            raise ValidationError(_("A DTE supports at most 20 global discounts."))
        discounts = []
        taxable_total = exempt_total = Decimal("0")
        for line in discount_lines:
            taxable, additional_code = self._line_taxes(line.tax_ids)
            if additional_code:
                raise ValidationError(
                    _("A global discount cannot carry an additional SII tax.")
                )
            value = -self._line_clp_amounts(line)[0]
            if taxable:
                taxable_total += value
            else:
                exempt_total += value
            discounts.append(
                {
                    "description": (line.name or _("Discount")).strip()[:45],
                    "value": str(int(value)),
                    "exempt": not taxable,
                }
            )
        return discounts, taxable_total, exempt_total

    def _line_clp_amounts(self, line):
        """Return the line subtotal and unit price in pesos."""
        subtotal = self._integer_amount(-line.balance, "invoice line subtotal")
        if line.currency_id == line.company_currency_id:
            return subtotal, self._decimal_text(line.price_unit)
        quantity = self._decimal(line.quantity)
        discount = self._decimal(line.discount)
        if not quantity or discount >= 100:
            raise ValidationError(
                _("A foreign-currency line needs a quantity and a price.")
            )
        gross = Decimal(subtotal) / (1 - discount / 100)
        return subtotal, self._decimal_text(
            (gross / quantity).quantize(Decimal("0.000001"))
        )

    def _other_currency(self, move, additional_taxes):
        """Return the OtraMoneda totals for an invoice in another currency."""
        if move.currency_id == move.company_id.currency_id:
            return None
        currency = move.currency_id
        lines = move.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        taxable = sum(
            line.price_subtotal for line in lines if self._line_taxes(line.tax_ids)[0]
        )
        exempt = sum(lines.mapped("price_subtotal")) - taxable
        additional = sum(
            -line.amount_currency
            for line in move.line_ids
            if line.tax_line_id.l10n_cl_sii_code in self.ADDITIONAL_TAX_CODES
        )
        digits = currency.decimal_places

        def amount(value):
            return f"{currency.round(value):.{digits}f}" if value else None

        rate = Decimal(str(move.amount_total_signed)) / Decimal(str(move.amount_total))
        return {
            "currency": currency.l10n_cl_short_name.strip(),
            "rate": self._decimal_text(rate.quantize(Decimal("0.0001"))),
            "net": amount(taxable),
            "exempt": amount(exempt),
            "vat": amount(move.amount_tax - additional),
            "total": amount(move.amount_total),
        }

    def _line_taxes(self, taxes):
        """Return whether the line bears VAT and its SII additional tax code."""
        additional = taxes.filtered(
            lambda tax: tax.l10n_cl_sii_code in self.ADDITIONAL_TAX_CODES
        )
        taxable = self._is_taxable_19_percent(taxes - additional)
        if len(additional) > 1:
            raise ValidationError(_("An invoice line supports one additional SII tax."))
        if additional and (
            not taxable or additional.amount_type != "percent" or additional.amount <= 0
        ):
            raise ValidationError(
                _(
                    "Additional SII taxes must be positive percentages on lines "
                    "that also bear VAT."
                )
            )
        return taxable, str(additional.l10n_cl_sii_code) if additional else None

    def _additional_taxes(self, move):
        """Group posted additional tax amounts by SII code for the totals."""
        result = {}
        for line in move.line_ids.filtered(
            lambda item: item.tax_line_id.l10n_cl_sii_code in self.ADDITIONAL_TAX_CODES
        ):
            tax = line.tax_line_id
            entry = result.setdefault(
                tax.l10n_cl_sii_code,
                {
                    "code": str(tax.l10n_cl_sii_code),
                    "rate": self._decimal_text(abs(tax.amount)),
                    "amount": Decimal("0"),
                },
            )
            if entry["rate"] != self._decimal_text(abs(tax.amount)):
                raise ValidationError(
                    _("One SII additional tax code cannot use two rates.")
                )
            entry["amount"] += self._decimal(-line.balance)
        additional = []
        for code in sorted(result):
            entry = result[code]
            amount = self._integer_amount(entry["amount"], "additional tax amount")
            if amount <= 0:
                raise ValidationError(
                    _("SII additional taxes must increase the invoice total.")
                )
            additional.append({**entry, "amount": str(int(amount))})
        return additional

    def _is_taxable_19_percent(self, taxes):
        percentages = set()
        for tax in taxes:
            if tax.amount == 0:
                continue
            # A -19% tax is a VAT withholding, not VAT charged to the receiver.
            if tax.amount_type != "percent" or tax.amount != 19:
                raise ValidationError(
                    _("This issuance flow supports only 19% VAT and exempt lines.")
                )
            percentages.add(abs(tax.amount))
        if len(percentages) > 1:
            raise ValidationError(
                _("An invoice line cannot mix VAT rates in this flow.")
            )
        return bool(percentages)

    def _partner_snapshot(self, partner, activity=None, activity_code=None):
        street = " ".join(
            part.strip() for part in (partner.street, partner.street2) if part
        )
        return {
            "vat": (partner.vat or "").strip(),
            "name": (partner.name or "").strip(),
            "activity": (
                activity or getattr(partner, "l10n_cl_activity_description", "") or ""
            ).strip(),
            "activity_code": activity_code,
            "address": street,
            "commune": (partner.city or "").strip(),
            "city": (partner.state_id.name or "").strip(),
        }

    def _integer_amount(self, value, label):
        amount = self._decimal(value)
        if amount != amount.to_integral_value():
            raise ValidationError(
                _("CLP %(label)s must be an integer amount.") % {"label": label}
            )
        return amount

    def _decimal_text(self, value):
        return format(self._decimal(value).normalize(), "f")

    def _decimal(self, value):
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ValidationError(
                _("Invoice monetary values must be numeric.")
            ) from error
        if not amount.is_finite():
            raise ValidationError(_("Invoice monetary values must be finite."))
        return amount

    def _chile_timestamp(self):
        return datetime.now(ZoneInfo("America/Santiago")).strftime("%Y-%m-%dT%H:%M:%S")
