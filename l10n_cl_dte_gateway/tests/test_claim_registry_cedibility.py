# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest.mock import MagicMock, Mock

from lxml import etree

from odoo.tests import TransactionCase

from ..services.claim_registry import ENDPOINTS, SiiClaimRegistryClient

CLAIMED = b"""<?xml version="1.0" encoding="UTF-8"?>
<S:Envelope xmlns:S="http://schemas.xmlsoap.org/soap/envelope/"><S:Body>
<ns2:consultarDocDteCedibleResponse
 xmlns:ns2="http://ws.registroreclamodte.diii.sdi.sii.cl"><return>
<codResp>24</codResp><descResp>DTE No Cedible, DTE reclamado por el
receptor</descResp></return></ns2:consultarDocDteCedibleResponse></S:Body>
</S:Envelope>"""


class TestClaimRegistryCedibility(TransactionCase):
    """consultarDocDteCedible tells whether an issued DTE can be assigned."""

    def test_cedibility_is_asked_for_the_issued_document(self):
        response = MagicMock()
        response.raw.read.return_value = CLAIMED
        session = Mock()
        session.post.return_value.__enter__ = Mock(return_value=response)
        session.post.return_value.__exit__ = Mock(return_value=False)
        auth = Mock()
        auth.token.return_value = "TOKEN123"
        client = SiiClaimRegistryClient(
            "production", session=session, authentication_factory=lambda: auth
        )

        result = client.check_cedibility(Mock(), "76.086.428-5", "33", 1234)

        self.assertEqual(result["code"], 24)
        self.assertIn("reclamado", result["description"])
        url = session.post.call_args.args[0]
        kwargs = session.post.call_args.kwargs
        self.assertEqual(url, ENDPOINTS["production"])
        self.assertEqual(kwargs["headers"]["Cookie"], "TOKEN=TOKEN123")
        body = etree.fromstring(kwargs["data"])
        method = body[0][0]
        self.assertEqual(etree.QName(method).localname, "consultarDocDteCedible")
        self.assertEqual(
            {child.tag: child.text for child in method},
            {
                "rutEmisor": "76086428",
                "dvEmisor": "5",
                "tipoDoc": "33",
                "folio": "1234",
            },
        )
