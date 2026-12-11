# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import io

from PIL import Image

from odoo.tests import TransactionCase, tagged

from ..report.dte_document_report import (
    TED_COLUMNS,
    TED_MODULE_PIXELS,
    TED_QUIET_ZONE_MODULES,
    TED_SECURITY_LEVEL,
    render_ted_barcode,
    ted_barcode_codewords,
)

BYTE_LATCH = 901
BYTE_LATCH_SIX = 924
MAX_CODEWORDS = 928


BINARY_TEXT = b"<IT1>Producto \xd1and\xfa &amp; &quot;B&quot;</IT1>"
UPPERCASE_TEXT = b"<IT1>PRODUCTO DE PRUEBA NUMERO 1234567890</IT1>"


def _ted(size, text=BINARY_TEXT):
    """Return a synthetic compact TED of exactly ``size`` bytes."""
    head = b'<TED version="1.0"><DD><RE>76000000-0</RE><TD>33</TD><F>1</F>'
    tail = b"</DD><FRMT>AAAA</FRMT></TED>"
    filler = (text * 80)[: size - len(head) - len(tail)]
    return head + filler + tail


def _bytes_from_codewords(words, size):
    """Decode byte-compacted codewords back into ``size`` bytes."""
    data = bytearray()
    full_groups = size // 6
    for index in range(full_groups):
        value = 0
        for word in words[index * 5 : index * 5 + 5]:
            value = value * 900 + word
        data += value.to_bytes(6, "big")
    data += bytes(words[full_groups * 5 : full_groups * 5 + size % 6])
    return bytes(data)


@tagged("post_install", "-at_install")
class TestTedBarcode(TransactionCase):
    """The TED stamp follows SII Instructivo Técnico A.2.5."""

    def _check_byte_mode(self, payload, latch):
        level, words = ted_barcode_codewords(payload)
        ec_count = 2 ** (TED_SECURITY_LEVEL + 1)
        self.assertEqual(level, TED_SECURITY_LEVEL)
        self.assertEqual(words[0], len(words) - ec_count)
        self.assertEqual(words[1], latch)
        self.assertEqual(len(words) % TED_COLUMNS, 0)
        self.assertLessEqual(len(words), MAX_CODEWORDS)
        self.assertEqual(_bytes_from_codewords(words[2:], len(payload)), payload)

    def test_codewords_use_byte_compaction_at_level_five(self):
        payload = _ted(797)
        self.assertNotEqual(len(payload) % 6, 0)
        self._check_byte_mode(payload, BYTE_LATCH)

    def test_six_byte_multiple_uses_the_alternate_latch(self):
        payload = _ted(798)
        self.assertEqual(len(payload) % 6, 0)
        self._check_byte_mode(payload, BYTE_LATCH_SIX)

    def test_large_ted_keeps_byte_mode_with_less_correction(self):
        payload = _ted(1051)
        level, words = ted_barcode_codewords(payload)
        self.assertEqual(level, TED_SECURITY_LEVEL - 1)
        self.assertEqual(words[1], BYTE_LATCH)
        self.assertLessEqual(len(words), MAX_CODEWORDS)
        self.assertEqual(_bytes_from_codewords(words[2:], len(payload)), payload)

    def test_ted_beyond_byte_capacity_still_renders(self):
        payload = _ted(1200, UPPERCASE_TEXT)
        _level, words = ted_barcode_codewords(payload)
        self.assertNotIn(words[1], (BYTE_LATCH, BYTE_LATCH_SIX))
        self.assertLessEqual(len(words), MAX_CODEWORDS)
        self.assertTrue(render_ted_barcode(payload))

    def test_ted_beyond_pdf417_capacity_is_refused(self):
        # render_ted_barcode turns this into a ValidationError.
        with self.assertRaisesRegex(ValueError, "PDF417 capacity"):
            ted_barcode_codewords(_ted(500) * 6)

    def test_image_has_quiet_zone_on_every_side(self):
        image = Image.open(
            io.BytesIO(base64.b64decode(render_ted_barcode(_ted(797))))
        ).convert("L")
        quiet = TED_QUIET_ZONE_MODULES * TED_MODULE_PIXELS
        symbol_modules = 17 * TED_COLUMNS + 69
        self.assertEqual(
            image.width,
            (symbol_modules + 2 * TED_QUIET_ZONE_MODULES) * TED_MODULE_PIXELS,
        )
        # The symbol bounding box starts exactly after the quiet zone.
        inverted = image.point(lambda pixel: 255 if pixel < 128 else 0)
        left, top, right, bottom = inverted.getbbox()
        self.assertEqual((left, top), (quiet, quiet))
        self.assertEqual(image.width - right, quiet)
        self.assertEqual(image.height - bottom, quiet)

    def test_layout_between_elements_is_removed_before_encoding(self):
        compact = _ted(797)
        spaced = compact.replace(b"><DD>", b">\n  <DD>")
        self.assertEqual(render_ted_barcode(spaced), render_ted_barcode(compact))
