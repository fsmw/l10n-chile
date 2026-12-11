from lxml import etree

from odoo.addons.l10n_cl_dte_note.services.note_snapshot import NoteSnapshotService
from odoo.addons.l10n_cl_dte_note.services.note_xml_composer import NoteXmlComposer
from odoo.addons.l10n_cl_dte_note.tests.common import DteNoteTestCase
from odoo.addons.l10n_cl_dte_signing.services.signature_service import SignatureService
from odoo.addons.l10n_cl_dte_xml.services.xml_composer import (
    SII_NAMESPACE,
    DteXmlComposer,
    _dte_schema,
)


class TestNoteXmlAndWizards(DteNoteTestCase):
    def test_discounted_notes_include_rounded_detail_discount_amounts(self):
        _source, _target, _note, _caf, snapshot = self._credit_snapshot()
        snapshot["lines"] = [
            {
                "name": "Discounted item A",
                "quantity": "299",
                "unit_price": "6303",
                "discount_percent": "10",
                "subtotal": "1696137",
            },
            {
                "name": "Discounted item B",
                "quantity": "517",
                "unit_price": "5352",
                "discount_percent": "25",
                "subtotal": "2075238",
            },
        ]
        for code in ["61", "56"]:
            with self.subTest(code=code):
                snapshot["document_code"] = code
                xml_bytes = NoteXmlComposer().compose_unsigned_document(snapshot)
                root = etree.fromstring(xml_bytes)
                details = root.findall(f".//{{{SII_NAMESPACE}}}Detalle")
                self.assertEqual(
                    [
                        detail.findtext(f"{{{SII_NAMESPACE}}}DescuentoMonto")
                        for detail in details
                    ],
                    ["188460", "691746"],
                )
                self.assertEqual(
                    [
                        detail.findtext(f"{{{SII_NAMESPACE}}}MontoItem")
                        for detail in details
                    ],
                    ["1696137", "2075238"],
                )
                DteXmlComposer()._validate_line_discounts(root)

    def _credit_snapshot(self):
        source, target, _source_snapshot = self.create_accepted_source()
        caf = self.validate_authorization(
            document_code="61", folio_start=760, folio_end=765
        )
        note = self.create_credit_note(source, target)
        note.action_post()
        snapshot = NoteSnapshotService().capture_note(note, caf, 760, "61")
        snapshot["ted_xml"] = NoteXmlComposer().compose_ted(snapshot, caf)
        return source, target, note, caf, snapshot

    def test_certification_text_correction_uses_two_references_and_zero_detail(self):
        _source, _target, _note, _caf, snapshot = self._credit_snapshot()
        snapshot["lines"] = [
            {
                "name": "Corrección de texto",
                "description": "Dice: actividad A debe decir: actividad B",
                "quantity": None,
                "unit_price": None,
                "discount_percent": None,
                "subtotal": "0",
                "exempt": False,
                "text_correction": True,
            }
        ]
        snapshot["totals"] = {
            "net": None,
            "exempt": None,
            "vat_rate": None,
            "vat": None,
            "total": "0",
        }
        snapshot["references"] = [
            {
                "line_number": 1,
                "document_type": "SET",
                "folio": "1",
                "date": snapshot["issue_date"],
                "reason": "CASO 12345-1",
                "reference_code": None,
            },
            {
                "line_number": 2,
                "document_type": "33",
                "folio": "120",
                "date": snapshot["issue_date"],
                "reason": "Dice: actividad A debe decir: actividad B",
                "reference_code": "2",
            },
        ]
        unsigned_xml = NoteXmlComposer().compose_unsigned_document(snapshot)
        self.create_signing_profile(environment="demo")
        xml_bytes = SignatureService().sign_document(
            self.company.with_user(self.dte_manager), "demo", unsigned_xml
        )
        root = etree.fromstring(xml_bytes)
        _dte_schema().assertValid(root)
        document = root.find(f"{{{SII_NAMESPACE}}}Documento")
        self.assertEqual(len(document.findall(f"{{{SII_NAMESPACE}}}Referencia")), 2)
        detail = document.find(f"{{{SII_NAMESPACE}}}Detalle")
        self.assertEqual(detail.findtext(f"{{{SII_NAMESPACE}}}MontoItem"), "0")
        self.assertIsNone(detail.find(f"{{{SII_NAMESPACE}}}QtyItem"))
        self.assertIsNone(detail.find(f"{{{SII_NAMESPACE}}}PrcItem"))

    def test_certification_note_signature_survives_envelope_embedding(self):
        _source, _target, _note, caf, snapshot = self._credit_snapshot()
        snapshot["certification"] = {"set_id": 1}
        self.create_signing_profile(environment="demo")
        unsigned_xml = NoteXmlComposer().compose_unsigned_document(snapshot)
        signed_xml = SignatureService().sign_document(
            self.company.with_user(self.dte_manager), "demo", unsigned_xml
        )
        envelope = etree.Element(
            f"{{{SII_NAMESPACE}}}EnvioDTE",
            nsmap={
                None: SII_NAMESPACE,
                "xsi": "http://www.w3.org/2001/XMLSchema-instance",
            },
        )
        set_dte = etree.SubElement(envelope, f"{{{SII_NAMESPACE}}}SetDTE")
        set_dte.append(etree.fromstring(signed_xml))
        embedded_dte = etree.tostring(
            set_dte[0], encoding="ISO-8859-1", xml_declaration=True
        )

        self.assertTrue(DteXmlComposer().validate_document(embedded_dte))

    def test_credit_wizard_creates_note(self):
        source, target, _snapshot = self.create_accepted_source()
        wizard = (
            self.env["account.move.reversal"]
            .with_user(self.dte_manager)
            .create(
                {
                    "move_ids": [(6, 0, [source.id])],
                    "date": source.invoice_date,
                    "journal_id": source.journal_id.id,
                    "reason": "Anulación documentada",
                    "dte_note_operation": "cancel",
                }
            )
        )
        wizard.reverse_moves()
        credit = wizard.new_move_ids.ensure_one()
        self.assertEqual(credit.l10n_latam_document_type_id.code, "61")
        self.assertEqual(credit.dte_note_target_document_id, target)
        self.assertEqual(credit.dte_note_reason, "Anulación documentada")
        self.assertEqual(credit.move_type, "out_refund")

    def test_note_demo_flow_keeps_response_evidence(self):
        source, target, _snapshot = self.create_accepted_source()
        self.validate_authorization(document_code="61", folio_start=770, folio_end=775)
        self.create_signing_profile()
        note = self.create_credit_note(source, target)
        note.action_post()
        issued = note.with_user(self.dte_manager).issue_dte()
        self.assertEqual(issued.document_code, "61")
        self.assertEqual(issued.preparation_state, "queued")
        self.assertTrue(issued.payload_digest)
        submission = self.env["l10n_cl.electronic.submission"].search(
            [("document_id", "=", issued.id)], limit=1
        )
        submission._job_send_to_sii()
        submission.invalidate_recordset()
        self.assertEqual(submission.state, "submitted")
        self.assertTrue(submission.track_id)
        self.assertTrue(
            issued.artifact_ids.filtered(lambda item: item.role == "sii_response")
        )

    def test_debit_wizard_cancels_an_accepted_credit_note(self):
        source, target, _snapshot = self.create_accepted_source()
        self.validate_authorization(document_code="61", folio_start=790, folio_end=795)
        self.validate_authorization(document_code="56", folio_start=796, folio_end=799)
        self.create_signing_profile()
        credit = self.create_credit_note(source, target)
        credit.action_post()
        document = credit.with_user(self.dte_manager).issue_dte()
        for state, role in (
            ("submitted", "sii_response"),
            ("accepted", "status_response"),
        ):
            document.action_record_transition(
                state,
                f"test_{state}",
                artifact_id=self.create_artifact(document, role, b"synthetic").id,
            )
        wizard = (
            self.env["account.debit.note"]
            .with_user(self.dte_manager)
            .with_context(active_model="account.move", active_ids=credit.ids)
            .create(
                {
                    "move_ids": [(6, 0, credit.ids)],
                    "reason": "Anula nota de credito",
                    "dte_note_operation": "cancel",
                }
            )
        )
        debit = self.env["account.move"].browse(wizard.create_debit()["res_id"])
        self.assertEqual(debit.l10n_latam_document_type_id.code, "56")
        self.assertEqual(debit.dte_note_target_document_id, document)
        debit.action_post()
        issued = debit.with_user(self.dte_manager).issue_dte()
        self.assertEqual(issued.document_code, "56")
        self.assertEqual(issued.note_target_document_id, document)

    def test_note_to_a_receiver_with_long_master_data_is_valid(self):
        name = "SOCIEDAD COMERCIAL & INVERSIONES LOS ANDES LIMITADA"
        region = self.env.ref("base.state_cl_06")
        self.receiver.write({"name": name, "state_id": region.id})
        _source, _target, _note, _caf, snapshot = self._credit_snapshot()
        self.create_signing_profile(environment="demo")

        xml_bytes = SignatureService().sign_document(
            self.company.with_user(self.dte_manager),
            "demo",
            NoteXmlComposer().compose_unsigned_document(snapshot),
        )

        root = etree.fromstring(xml_bytes)
        _dte_schema().assertValid(root)
        ns = {"sii": SII_NAMESPACE}
        self.assertEqual(
            root.findtext(".//sii:TED/sii:DD/sii:RSR", namespaces=ns), name[:40]
        )
        self.assertEqual(root.findtext(".//sii:RznSocRecep", namespaces=ns), name)
        self.assertEqual(
            root.findtext(".//sii:CiudadRecep", namespaces=ns), region.name[:20]
        )
