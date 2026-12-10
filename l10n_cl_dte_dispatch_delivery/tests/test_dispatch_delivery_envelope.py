# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from lxml import etree

from odoo.tests import tagged

from odoo.addons.l10n_cl_dte_dispatch.tests.common import DispatchRecordMixin
from odoo.addons.l10n_cl_dte_gateway.tests.common_certification_request import (
    configure_company_certification,
    create_sii_caf,
)
from odoo.addons.l10n_cl_dte_gateway.tests.test_production_readiness import (
    TestDteProductionReadiness,
)
from odoo.addons.l10n_cl_dte_report.tests.common import DteReportTestCase

NS = {"s": "http://www.sii.cl/SiiDte"}


@tagged("post_install", "-at_install")
class TestDispatchDeliveryEnvelope(DispatchRecordMixin, DteReportTestCase):
    """The guide reaches the customer in an EnvioDTE valid for its SII mode."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dispatch_values = cls.build_dispatch_values(cls.receiver)

    def _issued_guide(self):
        dispatch = self._create_dispatch()
        self._create_line(dispatch)
        dispatch.action_review()
        dispatch.action_freeze_snapshot()
        return dispatch, dispatch.action_issue_document()

    def _cover(self, dispatch, document):
        root = etree.fromstring(dispatch._dte_delivery_xml(document))
        self.assertEqual(etree.QName(root).localname, "EnvioDTE")
        self.assertEqual(root.findtext(".//s:IdDoc/s:TipoDTE", namespaces=NS), "52")
        cover = root.find("s:SetDTE/s:Caratula", NS)
        self.assertEqual(
            cover.findtext("s:RutReceptor", namespaces=NS), self.receiver.vat
        )
        return cover

    def test_certification_guide_envelope_declares_resolution_zero(self):
        configure_company_certification(self)
        create_sii_caf(self, "certification", code="52", folio_start=40)
        dispatch, document = self._issued_guide()
        self.assertEqual(document.sii_environment, "certification")
        cover = self._cover(dispatch, document)
        self.assertEqual(cover.findtext("s:NroResol", namespaces=NS), "0")
        self.assertEqual(
            cover.findtext("s:FchResol", namespaces=NS),
            self.company.dte_certification_resolution_date.isoformat(),
        )

    def test_production_guide_envelope_keeps_the_company_resolution(self):
        TestDteProductionReadiness.configure_company_production(self)
        self.company.sudo().dte_sii_environment = "production"
        TestDteProductionReadiness.create_production_caf(
            self, code="52", folio_start=60
        )
        dispatch, document = self._issued_guide()
        self.assertEqual(document.sii_environment, "production")
        cover = self._cover(dispatch, document)
        self.assertEqual(
            cover.findtext("s:NroResol", namespaces=NS),
            self.company.dte_sii_resolution_number,
        )
        self.assertEqual(
            cover.findtext("s:FchResol", namespaces=NS),
            self.company.dte_sii_resolution_date.isoformat(),
        )
