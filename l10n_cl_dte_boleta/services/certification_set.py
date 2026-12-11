# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from itertools import groupby
from zoneinfo import ZoneInfo

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tools import file_path

from odoo.addons.l10n_cl_dte_core.tools.xml_safety import (
    safe_fromstring,
    safe_xml_schema,
)
from odoo.addons.l10n_cl_dte_gateway.services.certification_response_parser import (
    soap_payload,
    text,
)
from odoo.addons.l10n_cl_dte_gateway.services.certification_transport import (
    CertificationSiiTransport,
)
from odoo.addons.l10n_cl_dte_signing.services.signature_service import SignatureService

from .boleta_envelope_composer import SII, XSI, _schema
from .boleta_issuance_adapter import BoletaIssuanceAdapter


class CertificationBoletaAdapter(BoletaIssuanceAdapter):
    def capture_snapshot(self, move, caf_authorization, folio_number, document_code):
        snapshot = super().capture_snapshot(
            move, caf_authorization, folio_number, document_code
        )
        snapshot.update(certification_case=move.ref, net_amount_indicator=None)
        for line, source in zip(
            snapshot["lines"],
            move.invoice_line_ids.filtered(lambda line: line.display_type == "product"),
            strict=True,
        ):
            if source.discount or any(
                t.amount and not t.price_include for t in source.tax_ids
            ):
                raise ValidationError(
                    move.env._("Enter undiscounted VAT-inclusive case prices.")
                )
            price = Decimal(str(source.price_unit))
            line.update(
                unit_price=format(price, "f"), subtotal=str(int(source.price_total))
            )
            # The set details are the exact case prices; without the gross
            # keys the composer serializes them as the SII accepted them.
            line.pop("gross_unit_price", None)
            line.pop("gross_subtotal", None)
            if source.product_uom_id == move.env.ref("uom.product_uom_kgm"):
                line["uom"] = "Kg"
        return snapshot


@lru_cache(maxsize=1)
def consumption_schema():
    return safe_xml_schema(
        file_path("l10n_cl_dte_gateway/static/xsd/ConsumoFolio_v10.xsd")
    )


def compose_consumption(company, envelope):
    root = safe_fromstring(envelope)
    ns = f"{{{SII}}}"
    docs = root.findall(f"{ns}SetDTE/{ns}DTE/{ns}Documento")
    values = {}
    dates = set()
    for doc in docs:
        header = doc.find(ns + "Encabezado")
        identity = header.find(ns + "IdDoc")
        folio = int(identity.findtext(ns + "Folio"))
        if identity.findtext(ns + "TipoDTE") != "39" or folio in values:
            raise ValidationError(company.env._("Expected distinct type 39 folios."))
        dates.add(identity.findtext(ns + "FchEmis"))
        totals = header.find(ns + "Totales")
        values[folio] = [
            int(totals.findtext(ns + key) or 0)
            for key in ("MntNeto", "IVA", "MntExe", "MntTotal")
        ]
    if len(dates) != 1:
        raise ValidationError(
            company.env._("The consumption report requires one issue date.")
        )
    day = dates.pop()
    report = etree.Element(
        ns + "ConsumoFolios", nsmap={None: SII, "xsi": XSI}, version="1.0"
    )
    report.set(f"{{{XSI}}}schemaLocation", SII + " ConsumoFolio_v10.xsd")
    body = etree.SubElement(report, ns + "DocumentoConsumoFolios", ID="ConsumoFolios")
    cover = etree.SubElement(body, ns + "Caratula", version="1.0")

    def add(parent, key, val):
        etree.SubElement(parent, ns + key).text = str(val)

    source = root.find(f"{ns}SetDTE/{ns}Caratula")
    for name in ("RutEmisor", "RutEnvia", "FchResol", "NroResol"):
        add(cover, name, source.findtext(ns + name))
    for name in ("FchInicio", "FchFinal"):
        add(cover, name, day)
    add(cover, "SecEnvio", 1)
    add(
        cover,
        "TmstFirmaEnv",
        datetime.now(ZoneInfo("America/Santiago")).strftime("%Y-%m-%dT%H:%M:%S"),
    )
    summary = etree.SubElement(body, ns + "Resumen")
    net, vat, exempt, total = map(sum, zip(*values.values(), strict=True))
    if net + vat + exempt != total:
        raise ValidationError(company.env._("Boleta totals do not balance."))
    for name, val in (
        ("TipoDocumento", 39),
        ("MntNeto", net),
        ("MntIva", vat),
        ("TasaIVA", 19 if net else 0),
        ("MntExento", exempt),
    ):
        if val:
            add(summary, name, val)
    for name, val in (
        ("MntTotal", total),
        ("FoliosEmitidos", len(values)),
        ("FoliosAnulados", 0),
        ("FoliosUtilizados", len(values)),
    ):
        add(summary, name, val)
    for _, group in groupby(enumerate(sorted(values)), lambda item: item[1] - item[0]):
        numbers = [folio for _, folio in group]
        used = etree.SubElement(summary, ns + "RangoUtilizados")
        add(used, "Inicial", numbers[0])
        add(used, "Final", numbers[-1])
    signed = SignatureService().sign_envelope(
        company, "certification", etree.tostring(report, encoding="ISO-8859-1")
    )
    consumption_schema().assertValid(safe_fromstring(signed))
    return signed


class BoletaSetTransport(CertificationSiiTransport):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind

    def validate_request(self, company, environment, request_bytes):
        self.validate_configuration(company, environment)
        root = safe_fromstring(request_bytes)
        schema = consumption_schema() if self.kind == "consumption" else _schema()
        schema.assertValid(root)
        SignatureService().verify_envelope_signature(request_bytes)
        cover = root.find(f".//{{{SII}}}Caratula")
        issuer, sender = text(cover, "RutEmisor"), text(cover, "RutEnvia")
        if self._rut(issuer) != self._rut(company.vat) or self._rut(
            sender
        ) != self._rut(company.dte_sii_sender_vat):
            raise ValidationError(company.env._("Unexpected SII issuer or sender."))
        return issuer, sender

    def query_envelope(self, company, environment, track_id):
        result = super().query_envelope(company, environment, track_id)
        if result["transport_code"] == "-11":
            result["state"] = "processing"
        if (
            self.kind == "consumption"
            and not result["counts"]
            and result["transport_code"] in {"RPR", "EPR"}
        ):
            payload = soap_payload(result["raw_response"], "getEstUp")
            if text(payload, "TRACKID", required=False) == track_id:
                result["state"] = (
                    "accepted_with_observations"
                    if result["transport_code"] == "RPR"
                    else "accepted"
                )
        return result
