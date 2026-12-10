# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from datetime import timedelta

from psycopg2 import IntegrityError

from odoo import fields
from odoo.tools import mute_logger

from .common import CafTestCase

AGE = {"demo": 0, "certification": 1, "production": 2}


class TestCafFolioEnvironment(CafTestCase):
    """Folio numbering is independent in each SII environment."""

    def _validated_caf(self, environment, folio_start, folio_end):
        """A validated CAF of type 33 issued for ``environment``."""
        self.company.sudo().dte_sii_environment = environment
        self.company.partner_id.sudo().vat = "76864280-K"
        self.create_trust_key()
        # Each environment's CAF is a distinct file, signed on its own date.
        signed_on = fields.Date.today() - timedelta(days=AGE[environment])
        caf_bytes = self.build_caf_xml(
            folio_start=folio_start, folio_end=folio_end, date_from=signed_on
        )
        authorization = (
            self.env["l10n_cl.caf.authorization"]
            .with_user(self.dte_manager)
            .create(
                {
                    "name": f"Synthetic {environment} CAF 33 {folio_start}",
                    "company_id": self.company.id,
                    "sii_environment": environment,
                    "is_synthetic": environment == "demo",
                    "document_code": "33",
                    "issuer_vat": "76864280-K",
                    "folio_start": folio_start,
                    "folio_end": folio_end,
                    "date_from": signed_on,
                    "caf_file": base64.b64encode(caf_bytes),
                }
            )
        )
        authorization.action_validate_authorization()
        return authorization

    def _reserve(self, environment, folio_start, folio_end, key):
        authorization = self._validated_caf(environment, folio_start, folio_end)
        document = self.create_document(source_key=f"folio-env-{key}")
        return authorization.action_reserve_folio(document, key), document

    def test_certification_caf_starts_at_its_first_folio_after_demo(self):
        demo, _demo_document = self._reserve("demo", 100, 103, "demo-first")

        folio, document = self._reserve("certification", 100, 103, "cert-first")

        self.assertEqual(demo.number, 100)
        self.assertEqual(folio.number, 100)
        self.assertEqual(folio.sii_environment, "certification")
        self.assertEqual(document.folio, 100)
        self.assertEqual(document.sii_environment, "certification")

    def test_production_caf_reuses_a_range_used_up_in_certification(self):
        self._reserve("certification", 1, 1, "cert-only")

        folio, document = self._reserve("production", 1, 1, "prod-only")

        self.assertEqual(folio.number, 1)
        self.assertEqual(document.folio, 1)
        self.assertEqual(folio.authorization_id.state, "exhausted")

    def test_folio_stays_unique_within_one_environment(self):
        folio, document = self._reserve("demo", 100, 103, "demo-unique")
        other = self.create_document(source_key="folio-env-demo-duplicate")
        with (
            mute_logger("odoo.sql_db"),
            self.assertRaises(IntegrityError),
            self.env.cr.savepoint(),
        ):
            self.env.cr.execute(
                "UPDATE l10n_cl_electronic_document SET folio = %s WHERE id = %s",
                [document.folio, other.id],
            )
        with (
            mute_logger("odoo.sql_db"),
            self.assertRaises(IntegrityError),
            self.env.cr.savepoint(),
        ):
            self.env.cr.execute(
                "INSERT INTO l10n_cl_caf_folio (authorization_id, company_id, "
                "document_code, sii_environment, number, document_id, "
                "reservation_key, state) "
                "SELECT authorization_id, company_id, document_code, "
                "sii_environment, number, %s, 'dup-key', 'reserved' "
                "FROM l10n_cl_caf_folio WHERE id = %s",
                [other.id, folio.id],
            )
