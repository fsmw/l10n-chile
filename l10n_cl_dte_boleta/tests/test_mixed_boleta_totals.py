# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import json
from decimal import Decimal
from unittest.mock import patch

from lxml import etree

from odoo import Command

from odoo.addons.l10n_cl_dte_account.services.dte_issuance_service import (
    DteIssuanceService,
)
from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase

from .sii_amounts import assert_sii_boleta_amounts


class TestMixedBoletaTotals(DteInvoiceTestCase):
    def test_mixed_accounting_boleta_reconciles_snapshot_and_signed_xml(self):
        invoice = self.make_invoice("39", post=False)
        taxable_line = invoice.invoice_line_ids.ensure_one()
        taxable_line.write(
            {
                "price_unit": 1000,
                "tax_ids": [Command.set(self.tax_19.ids)],
            }
        )
        invoice.write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Exempt service",
                            "product_id": self.product_a.id,
                            "quantity": 1,
                            "price_unit": 500,
                            "tax_ids": [Command.clear()],
                        }
                    )
                ]
            }
        )
        invoice.action_post()
        original_totals = (
            invoice.amount_untaxed,
            invoice.amount_tax,
            invoice.amount_total,
        )
        self.assertEqual(original_totals, (1500, 190, 1690))

        authorization = self.validate_authorization(
            document_code="39", folio_start=810, folio_end=815
        )
        self.create_signing_profile()
        adapter = invoice._get_dte_issuance_adapter("39")
        with patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit",
            return_value=Decimal("999999999"),
        ):
            document = DteIssuanceService().prepare(
                invoice.with_context(dte_caf_authorization_id=authorization.id),
                adapter,
                "39",
            )

        snapshot_artifact = document.artifact_ids.filtered(
            lambda artifact: artifact.role == "source_snapshot"
        )
        snapshot = json.loads(base64.b64decode(snapshot_artifact.content))
        self.assertEqual(
            snapshot["totals"],
            {
                "net": "1000",
                "exempt": "500",
                "vat_rate": "19",
                "vat": "190",
                "total": "1690",
            },
        )

        signed_artifact = document.artifact_ids.filtered(
            lambda artifact: artifact.role == "signed_xml"
        )
        signed_xml = base64.b64decode(signed_artifact.content, validate=True)
        adapter.validate_document(signed_xml)
        root = etree.fromstring(signed_xml)
        namespace = {"sii": "http://www.sii.cl/SiiDte"}
        self.assertEqual(root.findtext(".//sii:MntNeto", namespaces=namespace), "1000")
        self.assertEqual(root.findtext(".//sii:MntExe", namespaces=namespace), "500")
        self.assertEqual(root.findtext(".//sii:IVA", namespaces=namespace), "190")
        self.assertEqual(root.findtext(".//sii:MntTotal", namespaces=namespace), "1690")
        self.assertEqual(
            invoice.amount_untaxed, original_totals[0], "Issuance changed source net"
        )
        self.assertEqual(
            invoice.amount_tax, original_totals[1], "Issuance changed source VAT"
        )
        self.assertEqual(
            invoice.amount_total, original_totals[2], "Issuance changed source total"
        )
        self.assertEqual(document.preparation_state, "signed")
        self.assertFalse(
            self.env["l10n_cl.electronic.submission"].search(
                [("document_id", "=", document.id)]
            ),
            "prepare() must not enqueue or send the DTE",
        )

    # SII boleta rule: VAT-included details and MntNeto derived from the total.
    # Before this rule the invoice mode rejected these baskets: their line nets
    # did not add up to the untaxed total, or PrcItem had too many decimals.

    def _issue_round_globally_invoice(self, lines, folio):
        """Post a boleta invoice of ``(price, quantity, taxes)`` lines and issue it."""
        self.tax_19.company_id.sudo().tax_calculation_rounding_method = "round_globally"
        invoice = self.make_invoice("39", post=False)
        invoice.write(
            {
                "invoice_line_ids": [
                    Command.delete(line.id) for line in invoice.invoice_line_ids
                ]
                + [
                    Command.create(
                        {
                            "name": f"Product {price}",
                            "product_id": self.product_a.id,
                            "quantity": quantity,
                            "price_unit": price,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                    for price, quantity, taxes in lines
                ]
            }
        )
        invoice.action_post()
        authorization = self.validate_authorization(
            document_code="39", folio_start=folio, folio_end=folio + 5
        )
        self.create_signing_profile()
        adapter = invoice._get_dte_issuance_adapter("39")
        with patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit",
            return_value=Decimal("999999999"),
        ):
            document = DteIssuanceService().prepare(
                invoice.with_context(dte_caf_authorization_id=authorization.id),
                adapter,
                "39",
            )
        signed_xml = base64.b64decode(
            document.artifact_ids.filtered(
                lambda artifact: artifact.role == "signed_xml"
            ).content,
            validate=True,
        )
        adapter.validate_document(signed_xml)
        return invoice, etree.fromstring(signed_xml)

    def _vat_included_tax(self):
        return (
            self.env["account.tax"]
            .sudo()
            .create(
                {
                    "name": "Boleta test VAT 19% included",
                    "amount": 19,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "price_include_override": "tax_included",
                    "company_id": self.tax_19.company_id.id,
                }
            )
        )

    def test_vat_included_invoice_basket_derives_net_from_gross_total(self):
        tax = self._vat_included_tax()
        invoice, root = self._issue_round_globally_invoice(
            [(2990, 1, tax), (3490, 1, tax), (3290, 1, tax)], folio=900
        )
        self.assertEqual(
            (invoice.amount_untaxed, invoice.amount_tax, invoice.amount_total),
            (8210, 1560, 9770),
        )
        assert_sii_boleta_amounts(
            self,
            root,
            {"MntNeto": "8210", "IVA": "1560", "MntTotal": "9770"},
            [("1", "2990"), ("1", "3490"), ("1", "3290")],
        )

    def test_vat_included_invoice_quantities_fit_the_sii_schema(self):
        tax = self._vat_included_tax()
        _invoice, root = self._issue_round_globally_invoice(
            [(1990, 3, tax), (2490, 0.75, tax)], folio=910
        )
        assert_sii_boleta_amounts(
            self,
            root,
            {"MntNeto": "6587", "IVA": "1251", "MntTotal": "7838"},
            [("3", "5970"), ("0.75", "1868")],
        )

    def test_vat_excluded_line_rounding_goes_to_the_largest_line(self):
        invoice, root = self._issue_round_globally_invoice(
            [(102, 1, self.tax_19), (102, 1, self.tax_19)], folio=920
        )
        # Each line is 121.38 with VAT; the total VAT is rounded once: 243.
        self.assertEqual(invoice.invoice_line_ids.mapped("price_total"), [121, 121])
        self.assertEqual(invoice.amount_total, 243)
        assert_sii_boleta_amounts(
            self,
            root,
            {"MntNeto": "204", "IVA": "39", "MntTotal": "243"},
            [("1", "122"), ("1", "121")],
        )
