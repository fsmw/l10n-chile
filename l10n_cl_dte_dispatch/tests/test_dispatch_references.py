# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Dispatch type and references of the DTE 52 guide.

The guide must carry what the user entered: the dispatch type as
``TipoDespacho`` and each reference as a ``Referencia`` element. A reference
that SII would not accept blocks the review instead of disappearing.
"""

import base64

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase
from odoo.addons.l10n_cl_dte_xml.tests.golden import frozen_chile_now

from ..services.dispatch_issuance_adapter import DispatchIssuanceAdapter
from .common import DispatchRecordMixin, DispatchTestCommon

ADAPTER_MODULE = "odoo.addons.l10n_cl_dte_dispatch.services.dispatch_issuance_adapter"
SII = "{http://www.sii.cl/SiiDte}"
REFERENCE_MODEL = "l10n_cl.dte.dispatch.reference"


class DispatchReferenceMixin:
    def _create_reference(self, dispatch, **overrides):
        values = {
            "dispatch_id": dispatch.id,
            "referenced_document_type": "801",
            "referenced_folio": "OC-4500",
            "reference_date": "2026-11-10",
            "reason": "Orden de compra del cliente",
        }
        return self.env[REFERENCE_MODEL].create(dict(values, **overrides))

    def _validate(self, dispatch):
        return self.env["l10n_cl.dte.dispatch.validator"].validate(dispatch)


@tagged("post_install", "-at_install")
class TestDispatchReferenceRules(DispatchReferenceMixin, DispatchTestCommon):
    def test_dispatch_type_outside_sii_codes_is_rejected(self):
        dispatch = self._create_dispatch(dispatch_type_code="4")
        self._create_line(dispatch)

        errors = self._validate(dispatch)

        self.assertEqual(len(errors), 1)
        self.assertIn("dispatch type", str(errors[0]))

    def test_reference_without_code_is_valid(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)
        self._create_reference(dispatch)

        self.assertEqual(self._validate(dispatch), [])

    def test_incomplete_reference_is_rejected(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)
        self._create_reference(
            dispatch,
            referenced_document_type=False,
            referenced_folio=" ",
            reference_date=False,
        )

        errors = self._validate(dispatch)

        self.assertEqual(len(errors), 3)
        with self.assertRaises(UserError):
            dispatch.action_review()

    def test_reference_values_outside_the_xsd_are_rejected(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)
        self._create_reference(
            dispatch,
            referenced_document_type="8010",
            referenced_folio="1" * 19,
            reference_date="2051-01-01",
            reference_code="4",
            reason="x" * 91,
        )

        self.assertEqual(len(self._validate(dispatch)), 5)

    def test_more_than_forty_references_are_rejected(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)
        for number in range(41):
            self._create_reference(dispatch, referenced_folio=str(number + 1))

        errors = self._validate(dispatch)

        self.assertEqual(len(errors), 1)
        self.assertIn("40", str(errors[0]))

    def test_references_cannot_change_after_freeze(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)
        reference = self._create_reference(dispatch)
        dispatch.action_review()
        dispatch.action_freeze_snapshot()

        with self.assertRaises(UserError):
            reference.write({"referenced_folio": "OC-9999"})
        with self.assertRaises(UserError):
            reference.unlink()
        with self.assertRaises(UserError):
            self._create_reference(dispatch, referenced_folio="OC-1")

    def test_frozen_snapshot_keeps_the_references(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)
        self._create_reference(dispatch, reference_code="1")
        snapshot = self.env["l10n_cl.dte.dispatch.snapshot"]

        captured = snapshot.capture(dispatch)

        self.assertEqual(
            captured["references"],
            [
                {
                    "document_type": "801",
                    "folio": "OC-4500",
                    "date": "2026-11-10",
                    "reference_code": "1",
                    "reason": "Orden de compra del cliente",
                }
            ],
        )

    def test_snapshot_without_references_keeps_its_shape(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)

        captured = self.env["l10n_cl.dte.dispatch.snapshot"].capture(dispatch)

        self.assertNotIn("references", captured)


@tagged("post_install", "-at_install")
class TestDispatchReferenceXml(
    DispatchReferenceMixin, DispatchRecordMixin, DteInvoiceTestCase
):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dispatch_values = cls.build_dispatch_values(cls.receiver)

    def _prepare_signed_guide(self, dispatch, *, after_freeze=None):
        self._create_line(dispatch, description="Caja de repuestos", quantity=4)
        dispatch.action_review()
        dispatch.action_freeze_snapshot()
        if after_freeze:
            after_freeze(dispatch)
        self.validate_authorization(document_code="52", folio_start=60, folio_end=65)
        self.create_signing_profile()
        with frozen_chile_now(ADAPTER_MODULE, "2026-11-12T10:00:00"):
            document = dispatch.action_prepare_document()
        return base64.b64decode(document._get_signed_artifact().content)

    def test_signed_guide_carries_dispatch_type_and_references(self):
        dispatch = self._create_dispatch(dispatch_type_code="2")
        self._create_reference(dispatch)
        self._create_reference(
            dispatch,
            referenced_document_type="52",
            referenced_folio="17",
            reference_date="2026-11-11",
            reference_code="1",
            reason="Anula guia anterior",
        )

        signed_xml = self._prepare_signed_guide(dispatch)

        DispatchIssuanceAdapter(None).validate_document(signed_xml)
        document = etree.fromstring(signed_xml).find(f"{SII}Documento")
        id_doc = document.find(f"{SII}Encabezado/{SII}IdDoc")
        id_doc_tags = [child.tag.replace(SII, "") for child in id_doc]
        self.assertEqual(id_doc.findtext(f"{SII}TipoDespacho"), "2")
        self.assertEqual(
            id_doc_tags.index("TipoDespacho") + 1, id_doc_tags.index("IndTraslado")
        )
        tags = [child.tag.replace(SII, "") for child in document]
        self.assertEqual(
            tags[-5:], ["Detalle", "Referencia", "Referencia", "TED", "TmstFirma"]
        )
        first, second = document.findall(f"{SII}Referencia")
        self.assertEqual(
            [child.tag.replace(SII, "") for child in first],
            ["NroLinRef", "TpoDocRef", "FolioRef", "FchRef", "RazonRef"],
        )
        self.assertEqual(first.findtext(f"{SII}TpoDocRef"), "801")
        self.assertEqual(first.findtext(f"{SII}FolioRef"), "OC-4500")
        self.assertEqual(first.findtext(f"{SII}FchRef"), "2026-11-10")
        self.assertEqual(second.findtext(f"{SII}NroLinRef"), "2")
        self.assertEqual(second.findtext(f"{SII}CodRef"), "1")
        self.assertEqual(second.findtext(f"{SII}RazonRef"), "Anula guia anterior")

    def test_legacy_invalid_reference_blocks_issuance_before_the_folio(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)
        reference = self._create_reference(dispatch)
        dispatch.action_review()
        dispatch.action_freeze_snapshot()
        # Shape a reference could have before the review checked references.
        self.env.cr.execute(
            "UPDATE l10n_cl_dte_dispatch_reference "
            "SET reference_code = 'OC', referenced_document_type = NULL "
            "WHERE id = %s",
            [reference.id],
        )
        reference.invalidate_recordset()
        self.validate_authorization(document_code="52", folio_start=70, folio_end=75)
        self.create_signing_profile()

        with self.assertRaisesRegex(UserError, "Reference 1"):
            dispatch.action_prepare_document()

        documents = self.env["l10n_cl.electronic.document"].search(
            [("source_dispatch_id", "=", dispatch.id)]
        )
        self.assertFalse(documents)

    def test_legacy_dispatch_type_outside_sii_codes_is_not_sent(self):
        def corrupt_dispatch_type(dispatch):
            self.env.cr.execute(
                "UPDATE l10n_cl_dte_dispatch SET dispatch_type_code = '9' "
                "WHERE id = %s",
                [dispatch.id],
            )
            dispatch.invalidate_recordset(["dispatch_type_code"])

        signed_xml = self._prepare_signed_guide(
            self._create_dispatch(), after_freeze=corrupt_dispatch_type
        )

        DispatchIssuanceAdapter(None).validate_document(signed_xml)
        self.assertNotIn(b"<TipoDespacho>", signed_xml)
        self.assertNotIn(b"<Referencia>", signed_xml)
