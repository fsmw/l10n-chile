# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from unittest import TestCase

from ..services.sii_authorizations import authorized_codes


class TestSiiRegistry(TestCase):
    def test_registry_codes_are_bound_to_rut_and_not_withdrawn(self):
        content = """<table><tr><td>Rut</td><td>11111111-1</td></tr></table>
        <table><tr><td>Código</td><td>Descripción</td><td>Autorizado</td><td>Desautorizado</td></tr>
        <tr><td>43</td><td>Liquidación</td><td>14-08-2026</td><td></td></tr>
        <tr><td>41</td><td>Boleta</td><td>14-08-2026</td><td>15-08-2026</td></tr></table>"""
        self.assertEqual(authorized_codes(content, "11111111-1"), {"43"})
        with self.assertRaises(ValueError):
            authorized_codes(content, "22222222-2")
        with self.assertRaises(ValueError):
            authorized_codes(content.replace("Autorizado", "Changed"), "11111111-1")
