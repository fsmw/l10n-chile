# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import date
from decimal import Decimal

from odoo import models

# Formato DTE, field IndTraslado. Printed text follows the SII wording.
TRANSFER_TYPES = {
    "1": "Operación constituye venta",
    "2": "Ventas por efectuar",
    "3": "Consignaciones",
    "4": "Entrega gratuita",
    "5": "Traslados internos",
    "6": "Otros traslados no venta",
    "7": "Devolución de mercaderías",
    "8": "Traslado para exportación (no venta)",
    "9": "Venta para exportación",
}
# Manual de Muestras Impresas: only a guide whose operation is a sale has the
# cedible copy, and Res. Ex. SII 14/2005 sets its legend for guides.
CEDIBLE_TRANSFER_TYPES = frozenset({"1"})
CEDIBLE_LEGEND = "CEDIBLE CON SU FACTURA"


class DteDispatch(models.Model):
    _inherit = "l10n_cl.dte.dispatch"

    def _get_dte_fiscal_report_data(self):
        """Return the fiscal print values of the signed guide.

        The keys match ``l10n_cl_dte_report.fiscal_invoice_pdf``. Printed
        values come from the signed XML, so the paper matches the DTE.
        """
        self.ensure_one()
        report = self.env["report.l10n_cl_dte_dispatch_report.dispatch_guide"]
        guide, document = report._signed_guide(self)
        company = self.company_id
        currency = company.currency_id
        lines = [self._fiscal_line(line, currency) for line in guide["lines"]]
        totals = self._fiscal_totals(guide["totals"], currency)
        transfer = guide["transfer_indicator"]
        logo = company.logo if not company.uses_default_logo else False
        if isinstance(logo, bytes):
            logo = logo.decode("ascii")
        receiver = guide["receiver"]
        return {
            "code": "52",
            "title": "GUÍA DE DESPACHO ELECTRÓNICA",
            "folio": guide["folio"],
            "company": company.name.upper(),
            "rut": self._fiscal_vat(company.partner_id, guide["issuer"]["vat"]),
            "activity": guide["issuer"]["activity"],
            "office": self._fiscal_office(company),
            "address": ", ".join(
                filter(None, [company.street, company.street2, company.city])
            ),
            "email": company.email or "",
            "phone": company.phone or "",
            "logo": logo,
            "show_customer": True,
            "customer": receiver["name"],
            "customer_rut": receiver["vat"],
            "customer_activity": receiver["activity"],
            "customer_address": receiver["address"],
            "customer_city": receiver["commune"] or receiver["city"],
            "date": self._fiscal_date(guide["issue_date"]),
            "due_date": "",
            "payment": "",
            "payment_label": "Forma de pago",
            "origin": "",
            "is_receipt": False,
            "seller": "",
            "lines": lines,
            "has_discount": False,
            "references": [
                dict(reference, date=self._fiscal_date(reference["date"]))
                for reference in guide["references"]
            ],
            "totals": totals,
            "export_data": self._fiscal_transport(guide),
            "note": "",
            "words": self._fiscal_words(guide["totals"]["total"], currency),
            "stamp": guide["barcode"],
            **self._fiscal_resolution(company, document),
            "copies": ["original", "cedible"]
            if transfer in CEDIBLE_TRANSFER_TYPES
            else ["original"],
            "copy_labels": {"cedible": CEDIBLE_LEGEND},
            "draft": False,
            "compact": len(lines) <= 5
            and sum(len(line["description"]) for line in lines) <= 350
            and len(guide["references"]) <= 1,
        }

    def _fiscal_line(self, line, currency):
        quantity = format(Decimal(line["quantity"] or "0").normalize(), "f")
        return {
            "kind": "product",
            "description": line["name"],
            "quantity": quantity.replace(".", ","),
            "unit_price": self._fiscal_amount(line["unit_price"], currency),
            "discount_percent": "",
            "discount": "",
            "subtotal": self._fiscal_amount(line["amount"], currency),
        }

    def _fiscal_totals(self, totals, currency):
        rows = []
        if totals["net"]:
            rows.append(("TOTAL NETO", self._fiscal_amount(totals["net"], currency)))
        if totals["vat"]:
            rows.append(("I.V.A. 19%", self._fiscal_amount(totals["vat"], currency)))
        if totals["exempt"]:
            rows.append(
                ("TOTAL EXENTO", self._fiscal_amount(totals["exempt"], currency))
            )
        rows.append(("TOTAL", self._fiscal_amount(totals["total"], currency)))
        return rows

    def _fiscal_transport(self, guide):
        transfer = guide["transfer_indicator"]
        rows = [
            (
                "TIPO DE TRASLADO",
                f"{transfer}: {TRANSFER_TYPES.get(transfer, '')}".rstrip(": "),
            )
        ]
        transport = guide["transport"]
        for key, label in (
            ("vehicle_plate", "PATENTE"),
            ("carrier_vat", "RUT TRANSPORTISTA"),
            ("destination_address", "DIRECCIÓN DE DESTINO"),
        ):
            if transport.get(key):
                rows.append((label, transport[key]))
        return rows

    def _fiscal_resolution(self, company, document):
        """Res. number and year under the stamp; certification prints 0."""
        certification = document.sii_environment == "certification"
        resolution_date = (
            company.dte_certification_resolution_date
            if certification
            else company.dte_sii_resolution_date
        )
        return {
            "resolution": "0"
            if certification
            else company.dte_sii_resolution_number or "0",
            "resolution_date": resolution_date.year if resolution_date else "",
        }

    def _fiscal_office(self, company):
        selection = company._fields["dte_sii_regional_office"]
        labels = dict(selection._description_selection(company.env))
        return labels.get(company.dte_sii_regional_office) or ""

    def _fiscal_vat(self, partner, vat):
        if vat and hasattr(partner, "_format_dotted_vat_cl"):
            return partner._format_dotted_vat_cl(vat)
        return vat

    def _fiscal_date(self, value):
        return date.fromisoformat(value).strftime("%d/%m/%Y") if value else ""

    def _fiscal_words(self, amount, currency):
        """Return the total in words, in Spanish when es_CL is installed."""
        lang = "es_CL" if self.env["res.lang"]._lang_get("es_CL") else None
        currency = currency.with_context(lang=lang) if lang else currency
        return currency.amount_to_text(int(amount or 0))

    def _fiscal_amount(self, amount, currency):
        """Format like the invoice print: CLP without decimals, dot thousands."""
        return self.env["account.move"]._dte_report_format_amount(
            Decimal(amount or "0"), currency
        )
