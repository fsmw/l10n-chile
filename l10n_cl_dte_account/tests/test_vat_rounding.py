# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import json
from decimal import ROUND_HALF_UP, Decimal

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_issuance.services.dte_issuance_service import (
    DteIssuanceService,
)
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase


@tagged("post_install", "-at_install")
class TestVatRounding(DteInvoiceTestCase):
    """Formato DTE field 112: IVA equals the net amount times the VAT rate."""

    def _invoice(self, rounding, prices, currency=None):
        self.company.sudo().tax_calculation_rounding_method = rounding
        invoice = self.init_invoice(
            "out_invoice",
            partner=self.receiver,
            invoice_date=fields.Date.from_string("2026-01-15"),
            amounts=prices,
            taxes=[self.tax_19],
            currency=currency,
        )
        invoice.write({"l10n_latam_document_type_id": self.document_types["33"].id})
        invoice.action_post()
        return self.env["account.move"].with_user(self.dte_manager).browse(invoice.id)

    def _issue(self, invoice):
        adapter = invoice._get_dte_issuance_adapter("33")
        return DteIssuanceService().prepare(invoice, adapter, "33")

    def _vat_differs(self, invoice):
        net = -sum(invoice.invoice_line_ids.mapped("balance"))
        expected = int(Decimal(net * 19 / 100).quantize(1, ROUND_HALF_UP))
        return invoice.amount_tax_signed != expected

    def test_vat_rounded_per_line_is_refused_before_the_folio(self):
        """1,003 x 3: per-line VAT 573, but 3,009 x 19 % rounds to 572."""
        invoice = self._invoice("round_per_line", [1003, 1003, 1003])
        self.assertEqual(invoice.amount_tax, 573)
        self.validate_authorization(document_code="33", folio_start=700, folio_end=705)
        folios = self.env["l10n_cl.caf.folio"].search_count([])
        documents = self.env["l10n_cl.electronic.document"].search_count([])

        with self.assertRaisesRegex(ValidationError, r"573.*572.*Round Globally"):
            self._issue(invoice)

        self.assertEqual(self.env["l10n_cl.caf.folio"].search_count([]), folios)
        self.assertEqual(
            self.env["l10n_cl.electronic.document"].search_count([]), documents
        )

    def test_vat_rounded_globally_is_issued(self):
        invoice = self._invoice("round_globally", [1003, 1003, 1003])
        self.validate_authorization(document_code="33", folio_start=710, folio_end=715)
        self.create_signing_profile()

        document = self._issue(invoice)

        artifact = document.sudo().artifact_ids.filtered(
            lambda item: item.role == "source_snapshot"
        )
        snapshot = json.loads(base64.b64decode(artifact.content))
        self.assertEqual(snapshot["totals"]["net"], "3009")
        self.assertEqual(snapshot["totals"]["vat"], "572")

    def test_matching_vat_is_issued_whatever_the_rounding(self):
        """Per-line rounding alone is not refused: 1,005 x 3 gives 573 both ways."""
        invoice = self._invoice("round_per_line", [1005, 1005, 1005])
        self.validate_authorization(document_code="33", folio_start=720, folio_end=725)
        self.create_signing_profile()

        document = self._issue(invoice)

        self.assertEqual(document.document_code, "33")

    def test_global_rounding_with_tax_included_prices_is_issued(self):
        """1,001 x 3 tax included: net 2,524 and VAT 479, not 480.

        Rounding globally, Odoo computes VAT on unrounded bases. The setting
        cannot remove that difference, so it is not refused.
        """
        self.tax_19.sudo().price_include_override = "tax_included"
        invoice = self._invoice("round_globally", [1001, 1001, 1001])
        self.assertEqual(invoice.amount_untaxed, 2524)
        self.assertEqual(invoice.amount_tax, 479)
        self.validate_authorization(document_code="33", folio_start=730, folio_end=735)
        self.create_signing_profile()

        document = self._issue(invoice)

        self.assertEqual(document.document_code, "33")

    def test_foreign_currency_invoice_is_not_refused(self):
        """Lines and VAT are converted to pesos separately, so it is not refused."""
        usd = self.env.ref("base.USD").sudo()
        usd.active = True
        self.env["res.currency.rate"].sudo().create(
            {
                "name": "2026-01-01",
                "currency_id": usd.id,
                "company_id": self.company.id,
                "rate": 1 / 950,
            }
        )
        invoice = self._invoice("round_per_line", [10.03, 10.03, 10.03], usd)
        self.assertTrue(self._vat_differs(invoice))
        self.validate_authorization(document_code="33", folio_start=740, folio_end=745)
        self.create_signing_profile()

        document = self._issue(invoice)

        self.assertEqual(document.document_code, "33")
