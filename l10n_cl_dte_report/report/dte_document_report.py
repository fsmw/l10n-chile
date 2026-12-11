# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import importlib
import io
import re

from lxml import etree
from PIL import Image

from odoo import _, models
from odoo.exceptions import ValidationError

from odoo.addons.l10n_cl_dte_core.tools.xml_safety import safe_fromstring

from ..models.report_sample import _extract_ted_bytes

# pdf417gen 0.8.1 uses Pillow's Resampling enum, while Odoo 18's supported
# Python 3.10 image pin predates it. Provide the equivalent legacy constants
# only while importing pdf417gen, then restore Pillow's original module API.
_HAS_RESAMPLING = hasattr(Image, "Resampling")
if not _HAS_RESAMPLING:
    Image.Resampling = Image
try:
    _pdf417gen = importlib.import_module("pdf417gen")
finally:
    if not _HAS_RESAMPLING:
        delattr(Image, "Resampling")

_pdf417_encoding = importlib.import_module("pdf417gen.encoding")
encode_high = _pdf417_encoding.encode_high
encode_rows = _pdf417_encoding.encode_rows
compute_error_correction_code_words = importlib.import_module(
    "pdf417gen.error_correction"
).compute_error_correction_code_words
render_image = _pdf417gen.render_image

# SII Instructivo Técnico, Anexo 1, A.2.5: PDF417 in Byte Compaction Mode with
# error correction level 5, rows three times as tall as a module is wide, and
# a quiet zone of at least 0.25 inch on all four sides. Twelve data columns
# keep the module wide enough on an 80 mm thermal receipt; the quiet zone is
# part of the image so every printed layout keeps it.
TED_COLUMNS = 12
TED_SECURITY_LEVEL = 5
TED_MIN_SECURITY_LEVEL = 2
TED_MODULE_PIXELS = 3
TED_ROW_RATIO = 3
TED_QUIET_ZONE_MODULES = 38
PDF417_MAX_CODEWORDS = 928
PDF417_MAX_ROWS = 90
PDF417_MIN_ROWS = 3
PDF417_BASE = 900
BYTE_LATCH = 901
BYTE_LATCH_SIX = 924
PADDING_CODEWORD = 900


def _compact_bytes(payload):
    """Return Byte Compaction Mode codewords, latch included."""
    full_length = len(payload) - len(payload) % 6
    words = [BYTE_LATCH_SIX if len(payload) % 6 == 0 else BYTE_LATCH]
    for start in range(0, full_length, 6):
        value = int.from_bytes(payload[start : start + 6], "big")
        group = []
        for _index in range(5):
            value, word = divmod(value, PDF417_BASE)
            group.append(word)
        words.extend(reversed(group))
    words.extend(payload[full_length:])
    return words


def _fits(words, security_level):
    # Padding fills the last row, and the padded total must fit the symbol.
    rows = -(-(len(words) + 1 + 2 ** (security_level + 1)) // TED_COLUMNS)
    return rows * TED_COLUMNS <= PDF417_MAX_CODEWORDS and (
        PDF417_MIN_ROWS <= rows <= PDF417_MAX_ROWS
    )


def _byte_mode_codewords(data_words, security_level):
    ec_count = 2 ** (security_level + 1)
    padding = (-(len(data_words) + 1 + ec_count)) % TED_COLUMNS
    words = [len(data_words) + padding + 1, *data_words]
    words += [PADDING_CODEWORD] * padding
    return words + compute_error_correction_code_words(words, security_level)


def ted_barcode_codewords(payload):
    """Return the security level and codewords of the TED stamp.

    Byte Compaction Mode at level 5 is used whenever it fits. A TED too large
    for it keeps byte mode with less error correction, and a TED beyond byte
    capacity uses automatic compaction, so an issued document stays printable.
    """
    data_words = _compact_bytes(payload)
    for level in range(TED_SECURITY_LEVEL, TED_MIN_SECURITY_LEVEL - 1, -1):
        if _fits(data_words, level):
            return level, _byte_mode_codewords(data_words, level)
    for level in range(TED_SECURITY_LEVEL, TED_MIN_SECURITY_LEVEL - 1, -1):
        try:
            words = encode_high(payload, TED_COLUMNS, level)
        except ValueError:
            continue
        if len(words) <= PDF417_MAX_CODEWORDS:
            return level, words
    raise ValueError("The TED exceeds the PDF417 capacity.")


def render_ted_barcode(ted):
    """Encode the compact TED without reserializing its signed text."""
    # Remove layout between elements and preserve text and signature wrapping.
    payload = re.sub(rb">\n[ \t]*<", b"><", ted)
    try:
        level, words = ted_barcode_codewords(payload)
        rows = [
            words[start : start + TED_COLUMNS]
            for start in range(0, len(words), TED_COLUMNS)
        ]
        image = render_image(
            list(encode_rows(rows, TED_COLUMNS, level)),
            scale=TED_MODULE_PIXELS,
            ratio=TED_ROW_RATIO,
            padding=TED_QUIET_ZONE_MODULES * TED_MODULE_PIXELS,
        )
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=False)
    except (ValueError, OSError) as error:
        raise ValidationError(
            _("The TED could not be rendered as a PDF417 barcode.")
        ) from error
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _find_local_text(element, local_name):
    matches = [
        child
        for child in element.iter()
        if etree.QName(child).localname == local_name and child.text
    ]
    return matches[0].text.strip() if len(matches) == 1 else ""


class ReportDtePrintSample(models.AbstractModel):
    _name = "report.l10n_cl_dte_report.dte_print_sample"
    _description = "Chilean DTE Print Sample"

    def _get_report_values(self, docids, data=None):
        samples = self.env["l10n_cl.dte.report.sample"].browse(docids).exists()
        if len(samples) != len(docids):
            raise ValidationError(_("One or more print samples no longer exist."))
        output = {}
        for sample in samples:
            content = sample._get_signed_xml()
            ted = _extract_ted_bytes(content)
            root = safe_fromstring(content)
            barcode = render_ted_barcode(ted)
            document = next(
                (
                    element
                    for element in root.iter()
                    if etree.QName(element).localname == "Documento"
                ),
                None,
            )
            header = next(
                (
                    element
                    for element in root.iter()
                    if etree.QName(element).localname == "Encabezado"
                ),
                None,
            )
            if document is None or header is None:
                raise ValidationError(_("The signed DTE has no printable header."))
            output[sample.id] = {
                "barcode": barcode,
                "document_code": sample.document_code,
                "folio": sample.folio,
                "issue_date": _find_local_text(header, "FchEmis"),
                "issuer_vat": _find_local_text(header, "RUTEmisor"),
                "issuer_name": _find_local_text(header, "RznSoc")
                or _find_local_text(header, "RznSocEmisor"),
                "issuer_activity": _find_local_text(header, "GiroEmis")
                or _find_local_text(header, "GiroEmisor"),
                "issuer_address": _find_local_text(header, "DirOrigen"),
                "issuer_commune": _find_local_text(header, "CmnaOrigen"),
                "receiver_vat": _find_local_text(header, "RUTRecep"),
                "receiver_name": _find_local_text(header, "RznSocRecep"),
                "net": _find_local_text(header, "MntNeto"),
                "exempt": _find_local_text(header, "MntExe"),
                "vat": _find_local_text(header, "IVA"),
                "total": _find_local_text(header, "MntTotal"),
                "environment": sample.document_id.sii_environment,
                **sample.document_id._dte_print_resolution(),
                "references": [
                    {
                        "document_code": _find_local_text(reference, "TpoDocRef"),
                        "folio": _find_local_text(reference, "FolioRef"),
                        "date": _find_local_text(reference, "FchRef"),
                        "code": _find_local_text(reference, "CodRef"),
                        "reason": _find_local_text(reference, "RazonRef"),
                    }
                    for reference in document
                    if etree.QName(reference).localname == "Referencia"
                ],
                "details": [
                    {
                        "name": _find_local_text(detail, "NmbItem"),
                        "description": _find_local_text(detail, "DscItem"),
                        "quantity": _find_local_text(detail, "QtyItem"),
                        "amount": _find_local_text(detail, "MontoItem"),
                    }
                    for detail in document
                    if etree.QName(detail).localname == "Detalle"
                ],
            }
        return {
            "doc_ids": samples.ids,
            "doc_model": samples._name,
            "docs": samples,
            "sample_data": output,
        }
