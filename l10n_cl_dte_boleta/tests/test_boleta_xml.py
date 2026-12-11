import base64
import re
from decimal import Decimal
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from lxml import etree

from odoo.exceptions import ValidationError

from odoo.addons.l10n_cl_dte_boleta.services.boleta_snapshot import (
    BoletaSnapshotService,
)
from odoo.addons.l10n_cl_dte_boleta.services.boleta_xml_composer import (
    BoletaXmlComposer,
)
from odoo.addons.l10n_cl_dte_signing.services.signature_service import (
    SignatureService,
)
from odoo.addons.l10n_cl_dte_xml.services.xml_composer import (
    _extract_caf_bytes,
    _extract_dd_bytes,
)
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase

QUOTED_NAME = '\u00d1and\u00fa & Hijos "Ltda" O\'Higgins <sur>'
QUOTED_NAME_XML = b"\xd1and\xfa &amp; Hijos &#34;Ltda&#34; O&#39;Higgins &lt;sur&gt;"


def _sii_flattened(xml_bytes):
    """Apply the SII TED rule: drop line ends and blanks between tags."""
    return re.sub(rb">\s+<", b"><", xml_bytes)


def _verify_sha1_rsa(public_key, signature_b64, data):
    try:
        public_key.verify(
            base64.b64decode(re.sub(rb"\s+", b"", signature_b64)),
            data,
            padding.PKCS1v15(),
            hashes.SHA1(),
        )
    except InvalidSignature:
        return False
    return True


def _sii_frmt_is_valid(ted):
    """Verify FRMT as the SII does, independently of the signing service."""
    dd = _extract_dd_bytes(ted)
    rsapk = re.search(rb"<RSAPK>(.*?)</RSAPK>", dd, re.S).group(1)
    modulus, exponent = (
        int.from_bytes(
            base64.b64decode(
                re.search(rb"<%s>(.*?)</%s>" % (tag, tag), rsapk).group(1)
            ),
            "big",
        )
        for tag in (b"M", b"E")
    )
    key = rsa.RSAPublicNumbers(exponent, modulus).public_key()
    frmt = re.search(rb"<FRMT[^>]*>(.*?)</FRMT>", ted, re.S).group(1)
    return _verify_sha1_rsa(key, frmt, _sii_flattened(dd))


class TestBoletaXml(DteInvoiceTestCase):
    def _caf_with_quoted_issuer_name(self):
        """A CAF whose issuer name the SII wrote with a quote entity."""
        caf = self.build_caf_xml(document_code="39", folio_start=500, folio_end=503)
        caf = caf.replace(
            b"<RS>Synthetic Test Issuer</RS>",
            b"<RS>Synthetic &quot;Test&quot; Issuer</RS>",
        )
        data = re.search(rb"<DA>.*?</DA>", caf, re.S).group(0)
        signature = self.sii_test_key.sign(
            _sii_flattened(data), padding.PKCS1v15(), hashes.SHA1()
        )
        return re.sub(
            rb"(<FRMA[^>]*>).*?(</FRMA>)",
            lambda match: match.group(1) + base64.b64encode(signature) + match.group(2),
            caf,
            flags=re.S,
        )

    def _snapshot(self, code, exempt=False, caf_bytes=None):
        invoice = self.make_invoice(code, taxable=not exempt)
        service = BoletaSnapshotService()
        caf = self.validate_authorization(
            document_code=code,
            folio_start=500 if code == "39" else 510,
            folio_end=503 if code == "39" else 513,
            caf_bytes=caf_bytes,
        )
        with patch.object(
            service, "_annual_135_uf_limit", return_value=Decimal("999999999")
        ):
            snapshot = service.capture_invoice(invoice, caf, caf.folio_start, code)
        snapshot["ted_xml"] = BoletaXmlComposer().compose_ted(snapshot, caf)
        return invoice, caf, snapshot

    def test_type_39_xml_has_receipt_fields(self):
        _invoice, _caf, snapshot = self._snapshot("39")
        root = etree.fromstring(BoletaXmlComposer().compose_unsigned_document(snapshot))
        ns = {"sii": "http://www.sii.cl/SiiDte"}
        self.assertEqual(root.findtext(".//sii:TipoDTE", namespaces=ns), "39")
        self.assertEqual(root.findtext(".//sii:IndServicio", namespaces=ns), "3")
        # SII boletas carry VAT-included details and no IndMntNeto.
        self.assertIsNone(root.find(".//sii:IndMntNeto", namespaces=ns))
        self.assertEqual(
            root.findtext(".//sii:Detalle/sii:MontoItem", namespaces=ns),
            snapshot["totals"]["total"],
        )
        self.assertIsNotNone(root.find(".//sii:TED", namespaces=ns))

    def test_type_41_xml_has_exempt_amounts(self):
        _invoice, _caf, snapshot = self._snapshot("41", exempt=True)
        xml_bytes = BoletaXmlComposer().compose_unsigned_document(snapshot)
        root = etree.fromstring(xml_bytes)
        ns = {"sii": "http://www.sii.cl/SiiDte"}
        self.assertEqual(root.findtext(".//sii:TipoDTE", namespaces=ns), "41")
        self.assertEqual(
            root.findtext(".//sii:MntExe", namespaces=ns), snapshot["totals"]["exempt"]
        )
        self.assertIsNone(root.find(".//sii:IVA", namespaces=ns))
        self.assertEqual(root.findtext(".//sii:Detalle/sii:IndExe", namespaces=ns), "1")

    def test_invalid_boleta_fails_before_folio(self):
        invoice = self.make_invoice("39", post=False)
        service = BoletaSnapshotService()
        folio_count = self.env["l10n_cl.caf.folio"].search_count([])
        with self.assertRaisesRegex(ValidationError, "posted customer invoices"):
            service.validate_invoice_source(invoice, "39")
        self.assertEqual(self.env["l10n_cl.caf.folio"].search_count([]), folio_count)

    def test_ted_text_uses_the_sii_entities_for_special_characters(self):
        """RSR and IT1 escape quotes as the SII requires for the TED."""
        _invoice, caf, snapshot = self._snapshot("39")
        snapshot["receiver"]["name"] = QUOTED_NAME
        snapshot["lines"][0]["name"] = QUOTED_NAME
        ted = BoletaXmlComposer().compose_ted(snapshot, caf)
        dd = _extract_dd_bytes(ted)
        self.assertIn(b"<RSR>" + QUOTED_NAME_XML + b"</RSR>", dd)
        self.assertIn(b"<IT1>" + QUOTED_NAME_XML + b"</IT1>", dd)
        self.assertTrue(_sii_frmt_is_valid(ted))

        snapshot["ted_xml"] = ted
        root = etree.fromstring(BoletaXmlComposer().compose_unsigned_document(snapshot))
        ns = {"sii": "http://www.sii.cl/SiiDte"}
        self.assertEqual(
            root.findtext(".//sii:TED/sii:DD/sii:RSR", namespaces=ns), QUOTED_NAME
        )
        self.assertEqual(
            root.findtext(".//sii:RznSocRecep", namespaces=ns), QUOTED_NAME
        )

    def test_ted_keeps_the_caf_exactly_as_the_sii_issued_it(self):
        caf_file = self._caf_with_quoted_issuer_name()
        _invoice, caf, snapshot = self._snapshot("39", caf_bytes=caf_file)
        ted = snapshot["ted_xml"]
        caf_fragment = _extract_caf_bytes(caf_file)
        self.assertIn(caf_fragment, _extract_dd_bytes(ted))
        self.assertTrue(_sii_frmt_is_valid(ted))

        # The SII signature over DA still verifies inside the timbre.
        data = re.search(rb"<DA>.*?</DA>", _extract_dd_bytes(ted), re.S).group(0)
        frma = re.search(rb"<FRMA[^>]*>(.*?)</FRMA>", ted, re.S).group(1)
        self.assertTrue(
            _verify_sha1_rsa(self.sii_test_key.public_key(), frma, _sii_flattened(data))
        )

    def test_ted_first_item_is_the_item_name_within_the_schema_limit(self):
        """IT1 is the first NmbItem cut to 40 characters, as in the invoice TED."""
        self.create_signing_profile()
        invoice, caf, snapshot = self._snapshot("39")
        name = "Aceite de Oliva Extra Virgen Botella 500ml"
        snapshot["lines"][0]["name"] = name
        snapshot["lines"][0]["description"] = name + "\nPrensado en frio"
        composer = BoletaXmlComposer()
        snapshot["ted_xml"] = composer.compose_ted(snapshot, caf)
        self.assertIn(b"<IT1>" + name[:40].encode() + b"</IT1>", snapshot["ted_xml"])
        self.assertTrue(_sii_frmt_is_valid(snapshot["ted_xml"]))

        signed = SignatureService().sign_document(
            invoice.company_id.with_user(self.dte_manager),
            "demo",
            composer.compose_unsigned_document(snapshot),
        )
        self.assertTrue(composer.validate_document(signed))
