# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_account.services.dte_issuance_adapter import (
    InvoiceIssuanceAdapter,
)
from odoo.addons.l10n_cl_dte_gateway.services.production_response_parser import (
    parse_upload,
)
from odoo.addons.l10n_cl_dte_gateway.services.production_transport import (
    ProductionSiiTransport,
)
from odoo.addons.l10n_cl_dte_gateway.tests.test_certification_transport import (
    upload_response,
)
from odoo.addons.l10n_cl_dte_gateway.tests.test_production_readiness import (
    TestDteProductionReadiness,
)
from odoo.addons.l10n_cl_dte_xml.services.xml_composer import DteXmlComposer
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase

from ..services.purchase_issuance_adapter import PurchaseInvoiceIssuanceAdapter

NS = {"s": "http://www.sii.cl/SiiDte"}
SUPPLIER_VAT = "11111111-1"


@tagged("post_install", "-at_install")
class TestPurchaseIssue(DteInvoiceTestCase):
    """A vendor bill with total VAT retention issues a purchase invoice 46."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.document_types["46"] = cls.env["l10n_latam.document.type"].search(
            [("country_id", "=", cls.chile.id), ("code", "=", "46")], limit=1
        )
        cls.supplier = cls.env["res.partner"].create(
            {
                "name": "Vendedor Sintetico",
                "vat": SUPPLIER_VAT,
                "country_id": cls.chile.id,
                "l10n_cl_sii_taxpayer_type": "1",
                "l10n_cl_activity_description": "Agricultura",
                "street": "Camino Rural 300",
                "city": "Talca",
            }
        )
        cls.purchase_vat = cls._purchase_tax("Synthetic purchase VAT 19%", 19, 14)
        cls.total_retention = cls._purchase_tax("Synthetic 19% WH", -19, 15)

    @classmethod
    def _purchase_tax(cls, name, amount, sii_code):
        return (
            cls.env["account.tax"]
            .sudo()
            .create(
                {
                    "name": name,
                    "amount": amount,
                    "amount_type": "percent",
                    "type_tax_use": "purchase",
                    "tax_group_id": cls.tax_purchase_a.tax_group_id.id,
                    "company_id": cls.company.id,
                    "l10n_cl_sii_code": sii_code,
                }
            )
        )

    def _bill(self, lines, partner=None, code="46", move_type="in_invoice"):
        bill = self.env["account.move"].create(
            {
                "move_type": move_type,
                "partner_id": (partner or self.supplier).id,
                "invoice_date": fields.Date.from_string("2026-01-15"),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": name,
                            "quantity": quantity,
                            "price_unit": price,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                    for name, quantity, price, taxes in lines
                ],
            }
        )
        bill.l10n_latam_document_type_id = self.document_types[code]
        bill.action_post()
        return bill

    def _retained_bill(self, **kwargs):
        taxes = self.purchase_vat | self.total_retention
        return self._bill([("Trigo", 10, 5000, taxes)], **kwargs)

    def _issue(self, bill, folio=500):
        self.validate_authorization(
            document_code="46", folio_start=folio, folio_end=folio + 5
        )
        self.create_signing_profile()
        return bill.with_user(self.dte_manager).issue_dte()

    def _accept(self, document):
        for state, role in (
            ("submitted", "sii_response"),
            ("accepted", "status_response"),
        ):
            evidence = self.create_artifact(document, role, state.encode())
            document.action_record_transition(
                state, "test_" + state, artifact_id=evidence.id
            )

    def _signed(self, document):
        content = base64.b64decode(document.sudo()._get_signed_artifact().content)
        return content, etree.fromstring(content)

    def test_vendor_bill_issues_a_signed_46_with_total_retention(self):
        bill = self._retained_bill()
        self.assertEqual(bill.amount_total, 50000)
        self.assertTrue(bill.dte_issuance_available)
        document = self._issue(bill)
        self.assertEqual(document.document_code, "46")
        self.assertEqual(bill.l10n_latam_document_number.lstrip("0"), "500")
        content, root = self._signed(document)
        self.assertTrue(DteXmlComposer().validate_document(content))
        header = root.find("s:Documento/s:Encabezado", NS)
        self.assertEqual(header.findtext("s:IdDoc/s:TipoDTE", namespaces=NS), "46")
        self.assertEqual(
            header.findtext("s:Emisor/s:RUTEmisor", namespaces=NS),
            self.company.partner_id.vat,
        )
        self.assertEqual(
            header.findtext("s:Receptor/s:RUTRecep", namespaces=NS), SUPPLIER_VAT
        )
        self.assertIsNone(header.find("s:Emisor/s:CdgVendedor", NS))
        totals = header.find("s:Totales", NS)
        self.assertEqual(totals.findtext("s:MntNeto", namespaces=NS), "50000")
        self.assertEqual(totals.findtext("s:TasaIVA", namespaces=NS), "19.00")
        self.assertEqual(totals.findtext("s:IVA", namespaces=NS), "9500")
        retention = totals.find("s:ImptoReten", NS)
        self.assertEqual(retention.findtext("s:TipoImp", namespaces=NS), "15")
        self.assertEqual(retention.findtext("s:TasaImp", namespaces=NS), "19.00")
        self.assertEqual(retention.findtext("s:MontoImp", namespaces=NS), "9500")
        self.assertEqual(totals.findtext("s:MntTotal", namespaces=NS), "50000")
        detail = root.find("s:Documento/s:Detalle", NS)
        self.assertEqual(detail.findtext("s:CodImpAdic", namespaces=NS), "15")
        self.assertIn(b"<TD>46</TD>", content)
        self.assertIn(f"<RR>{SUPPLIER_VAT}</RR>".encode(), content)

    def test_exempt_line_is_reported_as_mntexe(self):
        taxes = self.purchase_vat | self.total_retention
        bill = self._bill(
            [
                ("Trigo", 10, 5000, taxes),
                ("Flete exento", 1, 7000, self.env["account.tax"]),
            ]
        )
        content, root = self._signed(self._issue(bill, folio=520))
        self.assertTrue(DteXmlComposer().validate_document(content, strict_sii=True))
        totals = root.find("s:Documento/s:Encabezado/s:Totales", NS)
        self.assertEqual(totals.findtext("s:MntNeto", namespaces=NS), "50000")
        self.assertEqual(totals.findtext("s:MntExe", namespaces=NS), "7000")
        self.assertEqual(totals.findtext("s:IVA", namespaces=NS), "9500")
        self.assertEqual(totals.findtext("s:MntTotal", namespaces=NS), "57000")
        self.assertEqual(bill.amount_total, 57000)
        exempt = root.findall("s:Documento/s:Detalle", NS)[1]
        self.assertEqual(exempt.findtext("s:IndExe", namespaces=NS), "1")
        self.assertIsNone(exempt.find("s:CodImpAdic", NS))

    def test_other_withholdings_are_refused(self):
        second_category = self._purchase_tax("Synthetic 2nd category", -15.25, 15)
        unsupported = self._purchase_tax("Synthetic retention code 40", -19, 40)
        cases = (
            (self.purchase_vat | second_category, "total VAT retention"),
            (self.purchase_vat | unsupported, "code 40 is not supported"),
            (self.purchase_vat, "must carry the total"),
            (self.total_retention, "only to lines with 19% VAT"),
        )
        for taxes, message in cases:
            with self.subTest(message=message):
                bill = self._bill([("Trigo", 1, 1000, taxes)])
                # Refused before a CAF folio is selected or reserved.
                with self.assertRaisesRegex(ValidationError, message):
                    bill.with_user(self.dte_manager).issue_dte()
                self.assertFalse(bill.dte_document_ids)

    def test_cancel_purchase_invoice_with_retained_vat(self):
        if "dte_note_target_document_id" not in self.env["account.move"]._fields:
            self.skipTest("Requires l10n_cl_dte_note")
        bill = self._retained_bill()
        target = self._issue(bill)
        self._accept(target)
        self.validate_authorization(document_code="61", folio_start=770, folio_end=770)
        wizard = (
            self.env["account.move.reversal"]
            .with_user(self.dte_manager)
            .create(
                {
                    "move_ids": [Command.set(bill.ids)],
                    "journal_id": bill.journal_id.id,
                    "date": bill.invoice_date,
                    "reason": "Anulación de compra",
                    "dte_note_operation": "cancel",
                }
            )
        )
        wizard.reverse_moves()
        credit = wizard.new_move_ids
        self.assertEqual(credit.move_type, "in_refund")
        credit.action_post()
        note = credit.issue_dte()
        _content, root = self._signed(note)
        ref = root.find(".//s:Referencia", NS)
        self.assertEqual(
            [
                ref.findtext("s:" + k, namespaces=NS)
                for k in ("TpoDocRef", "FolioRef", "CodRef")
            ],
            ["46", str(target.folio), "1"],
        )
        totals = self._totals(root)
        self.assertEqual(
            totals.findtext("s:ImptoReten/s:MontoImp", namespaces=NS), "9500"
        )
        self.assertEqual(totals.findtext("s:MntTotal", namespaces=NS), "50000")
        self.assertEqual(note.note_root_document_id, target)
        duplicate = wizard.copy()
        duplicate.move_ids = bill
        duplicate.reverse_moves()
        duplicate.new_move_ids.action_post()
        with self.assertRaisesRegex(ValidationError, "already has a cancellation"):
            duplicate.new_move_ids.issue_dte()

        for state, role in (
            ("submitted", "sii_response"),
            ("accepted", "status_response"),
        ):
            evidence = self.create_artifact(note, role, state.encode())
            note.action_record_transition(
                state, "test_" + state, artifact_id=evidence.id
            )
        self.validate_authorization(document_code="56", folio_start=880, folio_end=880)
        debit_wizard = (
            self.env["account.debit.note"]
            .with_user(self.dte_manager)
            .create(
                {
                    "move_ids": [Command.set(credit.ids)],
                    "journal_id": credit.journal_id.id,
                    "date": credit.invoice_date,
                    "reason": "Anulación total de la nota de crédito de compra",
                    "dte_note_operation": "cancel",
                }
            )
        )
        debit = credit.browse(debit_wizard.create_debit()["res_id"])
        self.assertEqual(debit.move_type, "in_invoice")
        debit.action_post()
        issued = debit.issue_dte()
        self.assertEqual(issued.note_target_document_id, note)
        self.assertEqual(issued.note_root_document_id, target)
        _, xml = self._signed(issued)
        ref = xml.find(".//s:Referencia", NS)
        self.assertEqual(
            [
                ref.findtext("s:" + key, namespaces=NS)
                for key in ("TpoDocRef", "FolioRef", "CodRef")
            ],
            ["61", str(note.folio), "1"],
        )
        self.assertEqual(
            self._totals(xml).findtext("s:MntTotal", namespaces=NS), "50000"
        )
        self.assertEqual(
            self._totals(xml).findtext("s:ImptoReten/s:MontoImp", namespaces=NS), "9500"
        )

    def _totals(self, root):
        return root.find("s:Documento/s:Encabezado/s:Totales", NS)

    def _retentions(self, totals):
        return [
            (
                node.findtext("s:TipoImp", namespaces=NS),
                node.findtext("s:TasaImp", namespaces=NS),
                node.findtext("s:MontoImp", namespaces=NS),
            )
            for node in totals.findall("s:ImptoReten", NS)
        ]

    def test_46_credit_note_without_its_reference_is_refused(self):
        """A 61 on the company's own 46 is a DTE to issue, not a supplier note."""
        if "dte_note_target_document_id" not in self.env["account.move"]._fields:
            self.skipTest("Requires l10n_cl_dte_note")
        bill = self._retained_bill()
        self._accept(self._issue(bill))
        credit = bill._reverse_moves(
            [
                {
                    "invoice_date": bill.invoice_date,
                    "date": bill.invoice_date,
                    "l10n_latam_document_type_id": self.document_types["61"].id,
                    "l10n_latam_document_number": "771",
                }
            ]
        )
        self.assertEqual(credit.move_type, "in_refund")
        self.assertFalse(credit.dte_note_target_document_id)
        with self.assertRaisesRegex(
            ValidationError, "must reference the accepted electronic document"
        ):
            credit.action_post()

    def test_total_retention_omits_ivanoret(self):
        _content, root = self._signed(self._issue(self._retained_bill(), folio=530))
        self.assertIsNone(self._totals(root).find("s:IVANoRet", NS))

    def test_partial_retention_issues_a_signed_46(self):
        cattle = self._purchase_tax("Synthetic cattle retention 8%", -8, 32)
        bill = self._bill([("Ganado", 10, 5000, self.purchase_vat | cattle)])
        self.assertEqual(bill.amount_total, 55500)
        content, root = self._signed(self._issue(bill, folio=540))
        self.assertTrue(DteXmlComposer().validate_document(content, strict_sii=True))
        totals = self._totals(root)
        self.assertEqual(totals.findtext("s:MntNeto", namespaces=NS), "50000")
        self.assertEqual(totals.findtext("s:IVA", namespaces=NS), "9500")
        self.assertEqual(self._retentions(totals), [("32", "8.00", "4000")])
        self.assertEqual(totals.findtext("s:IVANoRet", namespaces=NS), "5500")
        self.assertEqual(totals.findtext("s:MntTotal", namespaces=NS), "55500")
        detail = root.find("s:Documento/s:Detalle", NS)
        self.assertEqual(detail.findtext("s:CodImpAdic", namespaces=NS), "32")
        self.assertIn(b"<MNT>55500</MNT>", content)

    def test_total_and_partial_retentions_can_be_mixed(self):
        wheat = self._purchase_tax("Synthetic wheat retention 4%", -4, 34)
        bill = self._bill(
            [
                ("Trigo", 1, 10000, self.purchase_vat | wheat),
                ("Servicio", 1, 20000, self.purchase_vat | self.total_retention),
            ]
        )
        content, root = self._signed(self._issue(bill, folio=550))
        self.assertTrue(DteXmlComposer().validate_document(content, strict_sii=True))
        totals = self._totals(root)
        self.assertEqual(totals.findtext("s:IVA", namespaces=NS), "5700")
        self.assertEqual(
            self._retentions(totals),
            [("15", "19.00", "3800"), ("34", "4.00", "400")],
        )
        self.assertEqual(totals.findtext("s:IVANoRet", namespaces=NS), "1500")
        self.assertEqual(totals.findtext("s:MntTotal", namespaces=NS), "31500")
        self.assertEqual(bill.amount_total, 31500)
        codes = [
            detail.findtext("s:CodImpAdic", namespaces=NS)
            for detail in root.findall("s:Documento/s:Detalle", NS)
        ]
        self.assertEqual(codes, ["34", "15"])

    def test_partial_retention_rate_and_code_are_checked(self):
        cases = (
            (self._purchase_tax("Wrong cattle rate", -10, 32), "requires a -8%"),
            (self._purchase_tax("Gold retention", -19, 46), "46 is not supported"),
            (self._purchase_tax("Zero retention", -1, 49), "49 is not supported"),
        )
        for retention, message in cases:
            with self.subTest(message=message):
                bill = self._bill([("Ganado", 1, 1000, self.purchase_vat | retention)])
                with self.assertRaisesRegex(ValidationError, message):
                    bill.with_user(self.dte_manager).issue_dte()
                self.assertFalse(bill.dte_document_ids)
        wheat = self._purchase_tax("Synthetic wheat 4%", -4, 34)
        bill = self._bill(
            [("Trigo", 1, 1000, self.purchase_vat | wheat | self.total_retention)]
        )
        with self.assertRaisesRegex(ValidationError, "one VAT retention"):
            bill.with_user(self.dte_manager).issue_dte()

    def test_supplier_without_chilean_rut_is_refused(self):
        foreign = self.env["res.partner"].create(
            {
                "name": "Foreign Seller",
                "country_id": self.env.ref("base.ar").id,
                "l10n_cl_sii_taxpayer_type": "4",
                "street": "Calle 1",
                "city": "Mendoza",
            }
        )
        bill = self._retained_bill(partner=foreign)
        with self.assertRaisesRegex(ValidationError, "Supplier: enter a valid"):
            bill.with_user(self.dte_manager).issue_dte()

    def test_46_is_routed_only_from_vendor_bills(self):
        bill = self._retained_bill()
        self.assertIsInstance(
            bill._get_dte_issuance_adapter("46"), PurchaseInvoiceIssuanceAdapter
        )
        vendor_33 = self._bill([("Insumo", 1, 1000, self.purchase_vat)], code="33")
        self.assertFalse(vendor_33.dte_issuance_available)
        invoice = self.make_invoice(code="33")
        self.assertTrue(invoice.dte_issuance_available)
        adapter = invoice._get_dte_issuance_adapter("33")
        self.assertIs(type(adapter), InvoiceIssuanceAdapter)
        self.assertEqual(invoice._get_dte_allowed_move_types("46"), ("in_invoice",))
        self.assertEqual(invoice._get_dte_allowed_move_types("33"), ("out_invoice",))

    def test_production_upload_sends_the_46_in_an_envio_dte(self):
        TestDteProductionReadiness.configure_company_production(self)
        self.company.sudo().dte_sii_environment = "production"
        TestDteProductionReadiness.create_production_caf(
            self, code="46", folio_start=900
        )
        document = self._retained_bill().with_user(self.dte_manager).issue_dte()
        submission = (
            self.env["l10n_cl.electronic.submission"]
            .sudo()
            .search([("document_id", "=", document.id)])
        )
        receipt = parse_upload(
            upload_response(), self.company.vat, self.company.dte_sii_sender_vat
        )
        with patch.object(
            ProductionSiiTransport, "send_envelope", return_value=receipt
        ) as send:
            submission._job_send_to_sii()
        self.assertTrue(send.called, submission.sii_message)
        envelope = send.call_args.args[2]
        self.assertIn(b"<EnvioDTE", envelope)
        self.assertIn(b"<TpoDTE>46</TpoDTE>", envelope)
        self.assertEqual(submission.state, "submitted", submission.sii_message)
        self.assertEqual(document.fiscal_state, "submitted")
