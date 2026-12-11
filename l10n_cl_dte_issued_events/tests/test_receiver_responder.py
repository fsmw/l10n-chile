# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import datetime, timedelta

from freezegun import freeze_time
from lxml import etree

from odoo.tests import tagged

from .common import DS_NAMESPACE, RECEPTION, ReceiverEventsCase

OTHER_VAT = "76086428-5"


@tagged("post_install", "-at_install")
class TestReceiverResponderValidation(ReceiverEventsCase):
    """Only the actual DTE receiver can record emailed RespuestaDTE/EnvioRecibos."""

    def setUp(self):
        super().setUp()
        self.receiver.sudo().write({"vat": "76234567-6"})
        clock = freeze_time(datetime.fromisoformat(RECEPTION) + timedelta(days=2))
        clock.start()
        self.addCleanup(clock.stop)
        self.responses = self.env["l10n_cl.dte.receiver.response"].with_user(
            self.dte_manager
        )

    def _replace_and_resign(self, xml_bytes, old, new):
        """Build a validly signed copy with a substituted RUT."""
        root = etree.fromstring(xml_bytes.replace(old.encode(), new.encode(), 1))
        for sig in root.findall(f".//{{{DS_NAMESPACE}}}Signature"):
            sig.getparent().remove(sig)
        if root.tag.endswith("RespuestaDTE"):
            self.sign_child(root, root[0])
        else:
            set_recibos = root[0]
            recibo = set_recibos[1]
            self.sign_child(recibo, recibo[0])
            self.sign_child(root, set_recibos)
        return etree.tostring(root, encoding="ISO-8859-1", xml_declaration=True)

    def test_third_party_respuesta_dte_is_not_linked_to_dte(self):
        document, _move = self.issued_document(folio=701)
        forged = self._replace_and_resign(
            self.respuesta_dte(701, state="2"),
            "<RutResponde>76234567-6</RutResponde>",
            f"<RutResponde>{OTHER_VAT}</RutResponde>",
        )

        response = self.responses._import_xml(forged, "third_party.xml")

        self.assertEqual(response.match_state, "unmatched")
        self.assertFalse(response.document_ids)
        self.assertFalse(document.receiver_event_ids)
        self.assertEqual(document.receiver_state, "pending")
        self.assertIn(OTHER_VAT, response.diagnostics or "")

    def test_mismatched_item_receiver_rut_is_not_linked(self):
        document, _move = self.issued_document(folio=702)
        forged = self._replace_and_resign(
            self.respuesta_dte(702, state="2"),
            "<RUTRecep>76234567-6</RUTRecep>",
            f"<RUTRecep>{OTHER_VAT}</RUTRecep>",
        )

        response = self.responses._import_xml(forged, "wrong_recep.xml")

        self.assertEqual(response.match_state, "unmatched")
        self.assertFalse(document.receiver_event_ids)

    def test_third_party_envio_recibos_is_not_linked(self):
        document, _move = self.issued_document(folio=703)
        forged = self._replace_and_resign(
            self.envio_recibos(703),
            "<RutResponde>76234567-6</RutResponde>",
            f"<RutResponde>{OTHER_VAT}</RutResponde>",
        )

        response = self.responses._import_xml(forged, "third_party_recibos.xml")

        self.assertEqual(response.match_state, "unmatched")
        self.assertFalse(document.receiver_event_ids)
