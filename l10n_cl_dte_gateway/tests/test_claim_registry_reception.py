# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import datetime
from unittest.mock import MagicMock, Mock

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase

from ..services.claim_registry import SiiClaimRegistryClient


def reception_answer(value):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<S:Envelope xmlns:S="http://schemas.xmlsoap.org/soap/envelope/"><S:Body>'
        "<ns2:consultarFechaRecepcionSiiResponse "
        'xmlns:ns2="http://ws.registroreclamodte.diii.sdi.sii.cl">'
        f"<return>{value}</return></ns2:consultarFechaRecepcionSiiResponse>"
        "</S:Body></S:Envelope>"
    ).encode()


class TestClaimRegistryReception(TransactionCase):
    """consultarFechaRecepcionSii starts the Ley 19.983 eight-day window."""

    def _client(self, content):
        response = MagicMock()
        response.raw.read.return_value = content
        session = Mock()
        session.post.return_value.__enter__ = Mock(return_value=response)
        session.post.return_value.__exit__ = Mock(return_value=False)
        auth = Mock()
        auth.token.return_value = "TOKEN123"
        client = SiiClaimRegistryClient(
            "production", session=session, authentication_factory=lambda: auth
        )
        return client, session

    def test_reception_date_is_read_in_chile_local_time(self):
        client, session = self._client(reception_answer("02-12-2026 14:35:10"))

        received = client.reception_date(Mock(), "76.086.428-5", "33", 1234)

        self.assertEqual(received, datetime(2026, 12, 2, 14, 35, 10))
        body = etree.fromstring(session.post.call_args.kwargs["data"])
        method = body[0][0]
        self.assertEqual(etree.QName(method).localname, "consultarFechaRecepcionSii")
        self.assertEqual(
            {child.tag: child.text for child in method},
            {
                "rutEmisor": "76086428",
                "dvEmisor": "5",
                "tipoDoc": "33",
                "folio": "1234",
            },
        )

    def test_empty_answer_means_not_received_yet(self):
        client, _session = self._client(reception_answer(""))
        self.assertIsNone(client.reception_date(Mock(), "76086428-5", "33", 1))

    def test_unreadable_answer_is_refused(self):
        client, _session = self._client(reception_answer("tomorrow"))
        with self.assertRaises(ValidationError):
            client.reception_date(Mock(), "76086428-5", "33", 1)
