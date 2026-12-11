from lxml import etree

from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_xml.services.xml_composer import SII_NAMESPACE
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase

# 52 characters: over the 40 of the TED RSR, within the 100 of RznSocRecep.
LONG_NAME = "SOCIEDAD COMERCIAL & INVERSIONES LOS ANDES LIMITADA"
# Odoo names O'Higgins with 39 characters; the SII city allows 20.
OHIGGINS = "base.state_cl_06"


def _text(root, path):
    return root.findtext(path, namespaces={"sii": SII_NAMESPACE})


def _cut(value, size):
    return value[:size].rstrip()


@tagged("post_install", "-at_install")
class TestXsdFieldLengths(DteInvoiceTestCase):
    """Partner data longer than the SII schema still issues a valid DTE."""

    def _issue_xml(self, partner, folio):
        invoice = self.make_invoice(partner=partner)
        snapshot, authorization = self.capture(invoice, folio=folio)
        return etree.fromstring(self.validate_composed_xml(snapshot, authorization))

    def _receiver(self, **values):
        return self.receiver.copy(values)

    def test_long_legal_name_is_cut_only_in_the_ted(self):
        root = self._issue_xml(self._receiver(name=LONG_NAME), 900)

        self.assertEqual(_text(root, ".//sii:TED/sii:DD/sii:RSR"), _cut(LONG_NAME, 40))
        self.assertEqual(_text(root, ".//sii:Receptor/sii:RznSocRecep"), LONG_NAME)

    def test_receiver_region_and_address_are_cut_to_the_schema(self):
        region = self.env.ref(OHIGGINS)
        self.assertGreater(len(region.name), 20)
        partner = self._receiver(
            state_id=region.id,
            city="San Pedro de la Paz Oriente",
            street="Avenida Libertador Bernardo O'Higgins 1234, Oficina 56, Torre B",
            street2="Edificio Plaza",
            l10n_cl_activity_description=(
                "VENTA AL POR MAYOR DE MATERIALES DE CONSTRUCCION Y FERRETERIA"
            ),
        )

        root = self._issue_xml(partner, 910)

        receiver = ".//sii:Receptor/sii:"
        self.assertEqual(_text(root, receiver + "CiudadRecep"), _cut(region.name, 20))
        self.assertEqual(_text(root, receiver + "CmnaRecep"), _cut(partner.city, 20))
        self.assertEqual(
            _text(root, receiver + "DirRecep"),
            _cut(f"{partner.street} {partner.street2}", 70),
        )
        self.assertEqual(
            _text(root, receiver + "GiroRecep"),
            _cut(partner.l10n_cl_activity_description, 40),
        )

    def test_issuer_in_a_long_named_region_can_issue(self):
        region = self.env.ref(OHIGGINS)
        self.company.partner_id.sudo().state_id = region

        root = self._issue_xml(self.receiver, 920)

        self.assertEqual(
            _text(root, ".//sii:Emisor/sii:CiudadOrigen"), _cut(region.name, 20)
        )

    def test_issuer_long_activity_is_cut_to_the_schema(self):
        self.company.sudo().l10n_cl_activity_description = (
            "SERVICIOS INTEGRALES DE ASESORIA INFORMATICA, DESARROLLO DE SOFTWARE "
            "Y SOPORTE TECNICO"
        )

        root = self._issue_xml(self.receiver, 930)

        self.assertEqual(
            _text(root, ".//sii:Emisor/sii:GiroEmis"),
            _cut(self.company.l10n_cl_activity_description, 80),
        )
