# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).


from lxml import etree

from odoo import Command, fields
from odoo.tests import new_test_user

from odoo.addons.l10n_cl_dte_inbox.services.incoming_validation import xml_bytes
from odoo.addons.l10n_cl_dte_signing.services.signature_service import SignatureService
from odoo.addons.l10n_cl_dte_xml.services.ted_composer import DteTedComposer
from odoo.addons.l10n_cl_dte_xml.services.xml_composer import DteXmlComposer
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase

from ..services.common import MAPPING, IncomingAccountError
from ..services.evidence_service import IncomingAccountEvidenceService

NS = {"s": "http://www.sii.cl/SiiDte"}


class IncomingAccountCase(DteInvoiceTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        original_env = cls.env
        cls.env = cls.env(su=True)
        cls.receiver.sudo().write(
            {"vat": "76234567-6", "l10n_cl_sii_taxpayer_type": "1"}
        )
        cls.recipient_data = cls.setup_other_company(
            name="Synthetic incoming accounting",
            partner_id=cls.receiver.id,
            country_id=cls.chile.id,
            currency_id=cls.env.ref("base.CLP").id,
        )
        cls.recipient = cls.recipient_data["company"]
        cls.recipient.write(
            {"dte_sii_environment": "demo", "account_fiscal_country_id": cls.chile.id}
        )
        cls.recipient.currency_id.rounding = 1
        cls.supplier = cls.company.partner_id
        cls.supplier.write({"l10n_cl_sii_taxpayer_type": "1"})
        cls.purchase_journal = cls.recipient_data["default_journal_purchase"]
        cls.purchase_journal.write({"l10n_latam_use_documents": True})
        cls.expense = cls.recipient_data["default_account_expense"]
        group = cls.recipient_data["default_tax_purchase"].tax_group_id
        cls.purchase_vat = cls.env["account.tax"].create(
            dict(
                name="Synthetic purchase VAT",
                amount=19,
                amount_type="percent",
                type_tax_use="purchase",
                l10n_cl_sii_code=14,
                company_id=cls.recipient.id,
                tax_group_id=group.id,
                price_include_override="tax_excluded",
            )
        )
        cls.purchase_exempt = cls.purchase_vat.copy(
            dict(name="Synthetic exempt purchase", amount=0, l10n_cl_sii_code=0)
        )
        cls.recipient.write(
            dict(
                dte_inbox_account_journal_id=cls.purchase_journal.id,
                dte_inbox_account_vat_tax_id=cls.purchase_vat.id,
                dte_inbox_account_exempt_tax_id=cls.purchase_exempt.id,
                dte_inbox_account_enabled=True,
            )
        )
        cls.dte_manager.write({"company_ids": [Command.link(cls.recipient.id)]})
        cls.operator = new_test_user(
            cls.env,
            login="incoming_account_operator",
            groups="base.group_user,l10n_cl_dte_inbox_account.group_inbox_account_user",
            company_id=cls.recipient.id,
            company_ids=[Command.set([cls.recipient.id])],
            context={"no_reset_password": True},
        )
        cls.manager = new_test_user(
            cls.env,
            login="incoming_account_manager",
            groups=(
                "base.group_user,l10n_cl_dte_inbox_account.group_inbox_account_manager"
            ),
            company_id=cls.recipient.id,
            company_ids=[Command.set([cls.recipient.id])],
            context={"no_reset_password": True},
        )
        cls.reader = new_test_user(
            cls.env,
            login="incoming_account_reader",
            groups="base.group_user,l10n_cl_dte_core.group_dte_user",
            company_id=cls.recipient.id,
            company_ids=[Command.set([cls.recipient.id])],
            context={"no_reset_password": True},
        )
        cls.billing = new_test_user(
            cls.env,
            login="incoming_account_billing",
            groups="base.group_user,account.group_account_invoice",
            company_id=cls.recipient.id,
            company_ids=[Command.set([cls.recipient.id])],
            context={"no_reset_password": True},
        )
        cls.env = original_env

    def setUp(self):
        super().setUp()
        self.create_signing_profile()
        self.op_env = self.env(
            user=self.operator,
            context=dict(self.env.context, allowed_company_ids=[self.recipient.id]),
        )
        self.manager_env = self.env(
            user=self.manager,
            context=dict(self.env.context, allowed_company_ids=[self.recipient.id]),
        )
        self.unit = self.env.ref("uom.product_uom_unit")
        self.counter = 120000

    def signed(
        self,
        code="33",
        mixed=False,
        transform=None,
        global_discount=0,
        additional_tax=None,
    ):
        invoice = self.make_invoice(code=code, post=False, taxable=code == "33")
        invoice.invoice_line_ids.write(
            {"quantity": 1, "price_unit": 1000, "discount": 0}
        )
        if additional_tax:
            invoice.invoice_line_ids.tax_ids |= additional_tax
        if global_discount:
            # A negative line is issued as a DscRcgGlobal by the generator.
            line = invoice.invoice_line_ids[:1]
            invoice.write(
                {
                    "invoice_line_ids": [
                        Command.create(
                            dict(
                                name="Descuento comercial",
                                quantity=1,
                                price_unit=-global_discount,
                                account_id=line.account_id.id,
                                tax_ids=[Command.set(line.tax_ids.ids)],
                            )
                        )
                    ]
                }
            )
        if mixed:
            invoice.write(
                {
                    "invoice_line_ids": [
                        Command.create(
                            dict(
                                name="Exempt detail",
                                quantity=1,
                                price_unit=200,
                                account_id=self.company_data[
                                    "default_account_revenue"
                                ].id,
                                tax_ids=[Command.clear()],
                            )
                        )
                    ]
                }
            )
        invoice.action_post()
        self.counter += 10
        snapshot, caf = self.capture(invoice, code=code, folio=self.counter)
        composer = DteXmlComposer()
        snapshot["ted_xml"] = composer.compose_ted(snapshot, caf)
        unsigned = composer.compose_unsigned_document(snapshot)
        if transform:
            root = etree.fromstring(unsigned)
            transform(root)
            unsigned = xml_bytes(root)
        return SignatureService().sign_document(
            self.company.with_user(self.dte_manager), "demo", unsigned
        )

    def signed_note(self, code="61"):
        """Sign a supplier note citing an invoice; the composer only issues 33/34."""
        invoice = self.make_invoice(code="33", post=False, taxable=True)
        invoice.invoice_line_ids.write(
            {"quantity": 1, "price_unit": 1000, "discount": 0}
        )
        invoice.action_post()
        self.counter += 10
        snapshot, _caf = self.capture(invoice, code="33", folio=self.counter)
        note_caf = self.validate_authorization(
            document_code=code, folio_start=self.counter, folio_end=self.counter + 3
        )
        ted = DteTedComposer().compose_ted(
            {**snapshot, "document_code": code}, note_caf
        )
        unsigned = DteXmlComposer().compose_unsigned_document(
            {
                **snapshot,
                "ted_xml": ted,
                "references": [
                    {
                        "line_number": 1,
                        "document_type": "33",
                        "folio": "999",
                        "date": snapshot["issue_date"],
                        "reason": "Corrige monto",
                        "reference_code": "3",
                    }
                ],
            }
        )
        root = etree.fromstring(unsigned)
        for node in root.iter():
            if etree.QName(node).localname == "TipoDTE":
                node.text = code
            if etree.QName(node).localname == "Documento":
                node.set("ID", node.get("ID").replace("T33", "T" + code))
        return SignatureService().sign_document(
            self.company.with_user(self.dte_manager), "demo", xml_bytes(root)
        )

    def source(
        self,
        code="33",
        mixed=False,
        transform=None,
        reviewed=True,
        content=None,
        global_discount=0,
        additional_tax=None,
    ):
        content = content or self.signed(
            code=code,
            mixed=mixed,
            transform=transform,
            global_discount=global_discount,
            additional_tax=additional_tax,
        )
        incoming = (
            self.env["l10n_cl.incoming.dte"]
            .with_user(self.dte_manager)
            .with_company(self.recipient)
            .with_context(allowed_company_ids=[self.recipient.id])
            ._import_xml(content)
        )
        self.assertEqual(
            incoming.xml_validation_state, "validated", incoming.diagnostics
        )
        if reviewed:
            incoming.action_mark_reviewed()
        return incoming.with_env(self.op_env)

    def document(self, source):
        return IncomingAccountEvidenceService(self.op_env).read(source)

    def wizard(self, source=None, ready=True):
        source = source if source is not None else self.source()
        action = source.action_prepare_vendor_bill()
        wizard = self.op_env["l10n_cl.incoming.dte.bill.wizard"].browse(
            action["res_id"]
        )
        if ready:
            for line in wizard.line_ids:
                line.write(
                    dict(
                        account_id=self.expense.id,
                        tax_id=self.purchase_exempt.id
                        if line.source_exempt
                        else self.purchase_vat.id,
                        uom_id=self.unit.id,
                    )
                )
            wizard.action_refresh_preview()
            self.assertFalse(wizard.has_blockers, wizard.diagnostic_text)
        return wizard

    def bill(self, wizard):
        action = wizard.action_confirm()
        return self.op_env["account.move"].browse(action["res_id"])

    def mapping(self, **kwargs):
        values = dict(
            name="Explicit supplier default",
            company_id=self.recipient.id,
            partner_id=self.supplier.id,
            match_kind="default",
            account_id=self.expense.id,
            tax_id=self.purchase_vat.id,
        )
        values.update(kwargs)
        return self.manager_env[MAPPING].create(values)

    def manual_bill(self, source):
        doc = self.document(source)
        code = doc["identity"]["document_code"]
        values = dict(
            move_type="in_invoice",
            company_id=self.recipient.id,
            partner_id=self.supplier.id,
            journal_id=self.purchase_journal.id,
            currency_id=self.recipient.currency_id.id,
            invoice_date=source.issue_date,
            date=fields.Date.today(),
            l10n_latam_document_type_id=self.document_types[code].id,
            l10n_latam_document_number=str(source.folio),
            invoice_line_ids=[],
        )
        for line in doc["lines"]:
            values["invoice_line_ids"].append(
                Command.create(
                    dict(
                        name=line["name"],
                        account_id=self.expense.id,
                        quantity=float(line["quantity"]),
                        price_unit=float(line["unit_price"]),
                        discount=float(line["discount_percent"]),
                        product_uom_id=self.unit.id,
                        tax_ids=[
                            Command.set(
                                [
                                    self.purchase_exempt.id
                                    if line["exempt"]
                                    else self.purchase_vat.id
                                ]
                            )
                        ],
                    )
                )
            )
        if doc["identity"]["due_date"]:
            values.update(
                invoice_date_due=doc["identity"]["due_date"],
                invoice_payment_term_id=False,
            )
        return self.op_env["account.move"].create(values)

    def link_wizard(self, source, move):
        wizard = self.wizard(source, ready=False)
        wizard.write(dict(mode="link", existing_move_id=move.id))
        details = move.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        for line, target in zip(wizard.line_ids, details, strict=True):
            line.write(
                dict(
                    account_id=target.account_id.id,
                    tax_id=target.tax_ids.id,
                    uom_id=target.product_uom_id.id,
                    existing_line_id=target.id,
                )
            )
        wizard.action_refresh_preview()
        self.assertFalse(wizard.has_blockers, wizard.diagnostic_text)
        return wizard

    def claim(self, source, code, state="accepted"):
        """Register a registry action on ``source`` and leave it in ``state``."""
        manager = source.with_user(self.dte_manager).with_context(
            allowed_company_ids=[self.recipient.id]
        )
        response = manager.env["l10n_cl.incoming.dte.response"]._create_from_document(
            manager, code, f"Synthetic {code}", "Synthetic contract"
        )
        # Demo registers the action locally, as the SII registry would.
        response._job_send()
        self.assertEqual(response.state, "accepted")
        if state != "accepted":
            response._write_internal({"state": state})
        return response

    def assert_code(self, code, callable_, *args, **kwargs):
        with self.assertRaises(IncomingAccountError) as result:
            callable_(*args, **kwargs)
        self.assertEqual(result.exception.diagnostic["code"], code)
