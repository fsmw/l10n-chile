# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from decimal import Decimal
from unittest.mock import patch

from lxml import etree

from odoo import fields
from odoo.exceptions import UserError, ValidationError

from odoo.addons.l10n_cl_dte_gateway.tests.common_certification_request import (
    configure_company_certification,
    create_sii_caf,
    dte_status_response,
)
from odoo.addons.l10n_cl_dte_signing.services.signature_service import SignatureService
from odoo.addons.l10n_cl_dte_xml.tests.common import DteInvoiceTestCase

from ..services.boleta_envelope_composer import BoletaEnvelopeComposer
from ..services.boleta_snapshot import BoletaSnapshotService
from ..services.boleta_xml_composer import BoletaXmlComposer
from ..services.certification_set import BoletaSetTransport

NS = {"s": "http://www.sii.cl/SiiDte"}


class TestBoletaEnvelope(DteInvoiceTestCase):
    """A signed boleta travels in a signed, schema-valid EnvioBOLETA."""

    def _signed_boleta(self, code="39"):
        invoice = self.make_invoice(code, taxable=code == "39")
        caf = self.validate_authorization(
            document_code=code, folio_start=600, folio_end=603
        )
        service = BoletaSnapshotService()
        with patch.object(
            service, "_annual_135_uf_limit", return_value=Decimal(999999999)
        ):
            snapshot = service.capture_invoice(invoice, caf, 600, code)
        composer = BoletaXmlComposer()
        snapshot["ted_xml"] = composer.compose_ted(snapshot, caf)
        unsigned = composer.compose_unsigned_document(snapshot)
        self.company.sudo().write(
            {
                "dte_sii_environment": "certification",
                "dte_sii_sender_vat": "12345678-5",
                "dte_sii_resolution_number": "80",
                "dte_sii_resolution_date": fields.Date.to_date("2014-08-22"),
                "dte_certification_resolution_date": fields.Date.today(),
            }
        )
        self.create_signing_profile(environment="certification")
        company = self.company.with_user(self.dte_manager)
        return company, SignatureService().sign_document(
            company, "certification", unsigned
        )

    def test_boleta_is_wrapped_in_a_signed_envioboleta(self):
        company, signed = self._signed_boleta()
        envelope = BoletaEnvelopeComposer().compose(company, signed, "certification")
        root = etree.fromstring(envelope)
        self.assertEqual(etree.QName(root).localname, "EnvioBOLETA")
        self.assertEqual(
            root.findtext(".//s:Caratula/s:RutReceptor", namespaces=NS), "60803000-K"
        )
        self.assertEqual(root.findtext(".//s:SubTotDTE/s:TpoDTE", namespaces=NS), "39")
        self.assertEqual(root.findtext(".//s:Caratula/s:NroResol", namespaces=NS), "0")
        self.assertEqual(
            root.findtext(".//s:Caratula/s:FchResol", namespaces=NS),
            company.dte_certification_resolution_date.isoformat(),
        )
        self.assertEqual(len(root.findall("s:SetDTE/s:DTE", NS)), 1)

    def test_only_boletas_travel_in_an_envioboleta(self):
        company, signed = self._signed_boleta()
        forged = signed.replace(b"<TipoDTE>39</TipoDTE>", b"<TipoDTE>33</TipoDTE>")
        with self.assertRaises(ValidationError):
            BoletaEnvelopeComposer().compose(company, forged, "certification")

    def test_certification_set_and_consumption_workflow(self):
        configure_company_certification(self)
        create_sii_caf(self, "certification", code="39", folio_start=800)
        self.tax_19.price_include_override = "tax_included"
        cases = self.make_invoice("39") | self.make_invoice("39")
        for i, move in enumerate(cases, 1):
            move.ref = f"CASO-{i}"
        cases = cases.with_user(self.dte_manager)
        with patch.object(
            BoletaSnapshotService,
            "_annual_135_uf_limit",
            return_value=Decimal(999999999),
        ):
            action = cases.action_prepare_boleta_set()
        batch = cases.env[action["res_model"]].browse(action["res_id"])
        self.assertEqual(cases.action_prepare_boleta_set()["res_id"], batch.id)
        with self.assertRaises(UserError):
            cases[0].issue_dte()
        with self.assertRaises(UserError):
            cases[0].action_prepare_boleta_set()
        with self.assertRaises(UserError):
            batch.action_prepare_boleta_consumption()
        batch._write_internal({"state": "accepted"})
        report_action = batch.action_prepare_boleta_consumption()
        report = batch.browse(report_action["res_id"])
        self.assertEqual(batch.action_prepare_boleta_consumption()["res_id"], report.id)
        xml = etree.fromstring(base64.b64decode(report.request_xml))
        self.assertEqual(xml.findtext(".//s:FoliosUtilizados", namespaces=NS), "2")
        self.assertEqual(xml.findtext(".//s:Inicial", namespaces=NS), "800")
        self.assertEqual(xml.findtext(".//s:Final", namespaces=NS), "801")
        self.assertEqual(
            int(xml.findtext(".//s:MntTotal", namespaces=NS)),
            sum(cases.mapped("amount_total")),
        )

        report._write_internal(
            {"state": "accepted_with_observations", "track_id": "000123"}
        )
        cover = xml.find(".//s:Caratula", NS)
        day = cover.findtext("s:FchInicio", namespaces=NS)
        result = f"""<ResultadoConsumoFolios xmlns="{NS['s']}">
          <DocumentoResultadoConsumoFolios><Identificacion><Envio>
          <TrackId>123</TrackId><RutEmisor>{self.company.vat}</RutEmisor>
          <RutEnvia>{self.company.dte_sii_sender_vat}</RutEnvia></Envio>
          <CaratulaConsumoFolios><FchInicio>{day}</FchInicio><FchFinal>{day}</FchFinal>
          <SecEnvio>1</SecEnvio></CaratulaConsumoFolios></Identificacion>
          <Resultado><Estado>REPARO</Estado><CantidadReparos>2</CantidadReparos>
          <Reparos><Reparo><Codigo>250</Codigo><Descripcion>RVD optional</Descripcion>
          <Detalle>Caratula/FechaInicio</Detalle></Reparo><Reparo><Codigo>999</Codigo>
          <Descripcion>Other observation</Descripcion><Detalle>Ex</Detalle></Reparo>
          </Reparos></Resultado></DocumentoResultadoConsumoFolios></ResultadoConsumoFolios>"""
        wizard = report.env["l10n_cl.sii.envelope.result.import.wizard"].create(
            {
                "submission_id": report.id,
                "result_filename": "FOLMAIL.xml",
                "result_file": base64.b64encode(result.encode()),
            }
        )
        action = wizard.action_import()
        self.assertEqual(wizard.action_import()["res_id"], action["res_id"])
        self.assertIn("250", report.result_import_ids.observation_detail)
        self.assertIn("Other observation", report.result_import_ids.observation_detail)
        self.assertEqual(report.state, "accepted_with_observations")
        for old, new in [
            ("<TrackId>123", "<TrackId>124"),
            ("<SecEnvio>1", "<SecEnvio>2"),
            ("<CantidadReparos>2", "<CantidadReparos>1"),
        ]:
            wizard.result_file = base64.b64encode(result.replace(old, new).encode())
            with self.assertRaises(ValidationError):
                wizard.action_import()

    def test_consumption_observation_requires_matching_track(self):
        gateway = BoletaSetTransport("consumption")
        for returned, expected in [
            ("123", "accepted_with_observations"),
            ("", "outcome_unknown"),
        ]:
            answer = {
                "transport_code": "RPR",
                "counts": [],
                "raw_response": dte_status_response(track=returned, state="RPR"),
                "state": "outcome_unknown",
            }
            with patch(
                "odoo.addons.l10n_cl_dte_gateway.services.certification_transport."
                "CertificationSiiTransport.query_envelope",
                return_value=answer,
            ):
                result = gateway.query_envelope(self.company, "certification", "123")
            self.assertEqual(result["state"], expected)
