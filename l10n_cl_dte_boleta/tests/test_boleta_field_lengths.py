from decimal import Decimal
from unittest.mock import patch

from lxml import etree

from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_boleta.services.boleta_xml_composer import (
    BoletaXmlComposer,
)
from odoo.addons.l10n_cl_dte_signing.services.signature_service import SignatureService
from odoo.addons.l10n_cl_dte_xml.services.xml_composer import SII_NAMESPACE
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase

LONG_NAME = "SOCIEDAD COMERCIAL & INVERSIONES LOS ANDES LIMITADA"


@tagged("post_install", "-at_install")
class TestBoletaFieldLengths(DteInvoiceTestCase):
    def test_named_receiver_with_long_master_data_issues_a_valid_boleta(self):
        region = self.env.ref("base.state_cl_06")
        partner = self.receiver.copy({"name": LONG_NAME, "state_id": region.id})
        invoice = self.make_invoice("39", partner=partner)
        caf = self.validate_authorization(
            document_code="39", folio_start=930, folio_end=933
        )
        service = BoletaSnapshotService()
        with patch.object(
            service, "_annual_135_uf_limit", return_value=Decimal("999999999")
        ):
            snapshot = service.capture_invoice(invoice, caf, 930, "39")
        composer = BoletaXmlComposer()
        snapshot["ted_xml"] = composer.compose_ted(snapshot, caf)
        self.create_signing_profile()

        xml_bytes = SignatureService().sign_document(
            self.company.with_user(self.dte_manager),
            "demo",
            composer.compose_unsigned_document(snapshot),
        )

        self.assertTrue(composer.validate_document(xml_bytes))
        root = etree.fromstring(xml_bytes)
        ns = {"sii": SII_NAMESPACE}
        self.assertEqual(
            root.findtext(".//sii:TED/sii:DD/sii:RSR", namespaces=ns), LONG_NAME[:40]
        )
        self.assertEqual(root.findtext(".//sii:RznSocRecep", namespaces=ns), LONG_NAME)
        self.assertEqual(
            root.findtext(".//sii:CiudadRecep", namespaces=ns), region.name[:20]
        )
