# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Returns of boletas with VAT-included prices and globally rounded VAT.

The basket 2990 + 3490 + 3290 has line nets 2513 + 2933 + 2765 = 8211, while
its VAT is rounded once (1559.91 -> 1560) and the SII derives the net 8210
from the total. Each return is a native POS refund whose VAT the POS UI also
rounds once, so its credit note must reproduce those totals, keep MntNeto
equal to the sum of its details, and stay within the boleta capacity.
"""

import base64
from decimal import ROUND_HALF_UP, Decimal
from unittest.mock import patch

from lxml import etree

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_note.services.note_reference_service import (
    NoteReferenceService,
)
from odoo.addons.l10n_cl_dte_signing.tests.common import SigningTestCase

from ..services.pos_return_issuance_adapter import PosReturnIssuanceAdapter
from .common import PosReturnCase

NAMESPACE = {"sii": "http://www.sii.cl/SiiDte"}
PRICES = (2990, 3490, 3290)


@tagged("post_install", "-at_install")
class TestVatIncludedBoletaReturns(PosReturnCase, SigningTestCase):
    def setUp(self):
        super().setUp()
        self.dte_manager.sudo().write(
            {
                "company_id": self.company.id,
                "company_ids": [Command.link(self.company.id)],
            }
        )
        self.company.write({"tax_calculation_rounding_method": "round_globally"})
        tax = self.env["account.tax"].create(
            {
                "name": "Test VAT 19% included",
                "amount": 19,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include_override": "tax_included",
                "company_id": self.company.id,
            }
        )
        self.products = {
            price: self.create_product(
                f"VAT included return product {price}",
                self.categ_basic,
                price,
                tax_ids=[tax.id],
            )
            for price in PRICES
        }
        self.validate_authorization(document_code="39", folio_start=870, folio_end=879)
        self.validate_authorization(document_code="61", folio_start=880, folio_end=889)
        self.create_signing_profile()

    def _ui_rounded(self, data, vat):
        """Round lines to CLP and set the order VAT as the POS UI sends them.

        The test helper adds per-line taxes; the POS UI rounds VAT globally.
        """
        currency = self.company.currency_id
        for _command, _record_id, line in data["lines"]:
            line["price_subtotal"] = currency.round(line["price_subtotal"])
            line["price_subtotal_incl"] = currency.round(line["price_subtotal_incl"])
        data["amount_tax"] = vat
        return data

    def _sale(self, mode="session_summary"):
        self.company.dte_pos_accounting_mode = mode
        self.issue_patch.stop()
        try:
            self.open_new_session()
            data = self._ui_rounded(
                self.create_ui_order_data(
                    [(self.products[price], 1) for price in PRICES],
                    customer=self.customer,
                ),
                vat=1560,
            )
            with patch.object(
                BoletaSnapshotService,
                "_annual_135_uf_limit_for",
                return_value=Decimal("999999999"),
            ):
                response = self.env["pos.order"].sync_from_ui([data])
        finally:
            self.issue_patch.start()
        order = self.env["pos.order"].browse(response["pos.order"][0]["id"])
        self.assertEqual((order.amount_total, order.amount_tax), (9770, 1560))
        document = order._get_pos_dte_documents()
        self.assertEqual(len(document), 1)
        self.accept(document)
        return order

    def _return(self, original, prices, vat):
        sources = original.lines.filtered(
            lambda line: int(line.price_subtotal_incl) in prices
        ).sorted("id")
        data = self.create_ui_order_data(
            [(line.product_id, -1) for line in sources], customer=original.partner_id
        )
        data["dte_return_reason"] = "Synthetic VAT-included basket return"
        for order_line, source in zip(data["lines"], sources, strict=True):
            order_line[2]["refunded_orderline_id"] = source.id
        self.issue_patch.stop()
        try:
            credit = self.refund(original, data=self._ui_rounded(data, vat=-vat))
        finally:
            self.issue_patch.start()
        return credit

    def _credit_xml(self, credit):
        if credit.account_move.move_type == "out_refund":
            document = credit.account_move.dte_document_ids
        else:
            document = credit._get_pos_dte_documents()
        self.assertEqual(document.document_code, "61")
        artifact = document.artifact_ids.filtered(
            lambda item: item.role == "signed_xml"
        )
        signed_xml = base64.b64decode(artifact.content, validate=True)
        PosReturnIssuanceAdapter().validate_document(signed_xml)
        return etree.fromstring(signed_xml)

    def _assert_credit(self, credit, totals, reference_code):
        root = self._credit_xml(credit)
        found = {
            tag: root.findtext(f".//sii:Totales/sii:{tag}", namespaces=NAMESPACE)
            for tag in ("MntNeto", "IVA", "MntTotal")
        }
        self.assertEqual(found, totals)
        self.assertEqual(
            root.findtext(".//sii:Referencia/sii:CodRef", namespaces=NAMESPACE),
            reference_code,
        )
        details = 0
        for item in root.iterfind(".//sii:Detalle", NAMESPACE):
            amount = int(item.findtext("sii:MontoItem", namespaces=NAMESPACE))
            price = Decimal(item.findtext("sii:PrcItem", namespaces=NAMESPACE))
            quantity = Decimal(item.findtext("sii:QtyItem", namespaces=NAMESPACE))
            self.assertEqual(
                (price * quantity).quantize(Decimal(1), ROUND_HALF_UP), amount
            )
            details += amount
        self.assertEqual(details, int(found["MntNeto"]))

    def _assert_fully_credited(self, original):
        available = NoteReferenceService(self.env).calculate_available_amounts(
            original._get_pos_dte_documents()
        )
        self.assertEqual(
            {key: available[key] for key in ("net", "exempt", "vat", "total")},
            {"net": 0, "exempt": 0, "vat": 0, "total": 0},
        )
        for line in available["lines"].values():
            self.assertEqual(line["total"], 0)
            self.assertEqual(Decimal(line["quantity"]), 0)

    def test_full_return_cancels_with_sii_totals(self):
        original = self._sale()
        credit = self._return(original, PRICES, vat=1560)
        self.assertEqual(credit.dte_return_operation, "cancel")
        self._assert_credit(
            credit, {"MntNeto": "8210", "IVA": "1560", "MntTotal": "9770"}, "1"
        )
        self._assert_fully_credited(original)

    def test_each_single_line_return_credits_its_own_rounding(self):
        expected = {
            2990: ("2513", "477"),
            3490: ("2933", "557"),
            3290: ("2765", "525"),
        }
        for price, (net, vat) in expected.items():
            with self.subTest(price=price):
                original = self._sale()
                credit = self._return(original, (price,), vat=int(vat))
                self._assert_credit(
                    credit, {"MntNeto": net, "IVA": vat, "MntTotal": str(price)}, "3"
                )

    def test_two_lines_then_the_last_one_credit_the_whole_boleta(self):
        original = self._sale()
        first = self._return(original, (3490, 3290), vat=1083)
        self._assert_credit(
            first, {"MntNeto": "5697", "IVA": "1083", "MntTotal": "6780"}, "3"
        )
        last = self._return(original, (2990,), vat=477)
        self._assert_credit(
            last, {"MntNeto": "2513", "IVA": "477", "MntTotal": "2990"}, "3"
        )
        self._assert_fully_credited(original)

    def test_one_line_then_the_other_two_credit_the_whole_boleta(self):
        original = self._sale()
        first = self._return(original, (2990,), vat=477)
        self._assert_credit(
            first, {"MntNeto": "2513", "IVA": "477", "MntTotal": "2990"}, "3"
        )
        last = self._return(original, (3490, 3290), vat=1083)
        self._assert_credit(
            last, {"MntNeto": "5697", "IVA": "1083", "MntTotal": "6780"}, "3"
        )
        self._assert_fully_credited(original)

    def test_per_order_invoice_full_return_credits_the_boleta(self):
        original = self._sale("per_order_invoice")
        self.assertEqual(original.account_move.amount_untaxed, 8210)
        credit = self._return(original, PRICES, vat=1560)
        self.assertEqual(credit.account_move.move_type, "out_refund")
        self._assert_credit(
            credit, {"MntNeto": "8210", "IVA": "1560", "MntTotal": "9770"}, "1"
        )
        self._assert_fully_credited(original)

    def test_per_order_invoice_partial_returns_credit_the_boleta(self):
        original = self._sale("per_order_invoice")
        first = self._return(original, (2990,), vat=477)
        self.assertEqual(first.account_move.move_type, "out_refund")
        self._assert_credit(
            first, {"MntNeto": "2513", "IVA": "477", "MntTotal": "2990"}, "3"
        )
        last = self._return(original, (3490, 3290), vat=1083)
        self._assert_credit(
            last, {"MntNeto": "5697", "IVA": "1083", "MntTotal": "6780"}, "3"
        )
        self._assert_fully_credited(original)

    def test_returning_a_line_twice_is_refused(self):
        original = self._sale()
        self._return(original, (2990,), vat=477)
        credits = self.env["l10n_cl.electronic.document"].search_count(
            [("document_code", "=", "61"), ("company_id", "=", self.company.id)]
        )
        refunds = len(original.lines.refund_orderline_ids)
        # Lines keep only their VAT-included total and quantity as capacity;
        # the quantity bound still refuses a second credit of the same line.
        with (
            self.assertRaisesRegex(
                ValidationError, "exceeds the remaining original quantity"
            ),
            self.env.cr.savepoint(),
        ):
            self._return(original, (2990,), vat=477)
        self.assertEqual(len(original.lines.refund_orderline_ids), refunds)
        self.assertEqual(
            self.env["l10n_cl.electronic.document"].search_count(
                [("document_code", "=", "61"), ("company_id", "=", self.company.id)]
            ),
            credits,
        )
