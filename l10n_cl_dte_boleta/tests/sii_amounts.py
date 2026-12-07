# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""SII amount rules for boleta XML, shared by the boleta and POS tests.

Boleta details carry VAT-included amounts and the document has no
``IndMntNeto``. ``MntNeto`` is ``(MntTotal - MntExe) / 1.19`` rounded half up,
``IVA`` is the taxable gross minus ``MntNeto``, the details add up to
``MntTotal`` and each ``PrcItem`` times ``QtyItem`` gives its ``MontoItem``.
"""

from decimal import ROUND_HALF_UP, Decimal

NAMESPACE = {"sii": "http://www.sii.cl/SiiDte"}
TOTAL_TAGS = ("MntNeto", "MntExe", "IVA", "MntTotal")


def assert_sii_boleta_amounts(testcase, root, totals, details):
    """Check the SII rules and the expected totals and (quantity, amount) details."""
    testcase.assertIsNone(root.find(".//sii:IndMntNeto", namespaces=NAMESPACE))
    found_totals = {
        tag: root.findtext(f".//sii:Totales/sii:{tag}", namespaces=NAMESPACE)
        for tag in TOTAL_TAGS
    }
    testcase.assertEqual(found_totals, {tag: totals.get(tag) for tag in TOTAL_TAGS})
    found_details = []
    for detail in root.iterfind(".//sii:Detalle", NAMESPACE):
        price = Decimal(detail.findtext("sii:PrcItem", namespaces=NAMESPACE))
        quantity = Decimal(detail.findtext("sii:QtyItem", namespaces=NAMESPACE))
        amount = detail.findtext("sii:MontoItem", namespaces=NAMESPACE)
        testcase.assertEqual(
            (price * quantity).quantize(Decimal(1), ROUND_HALF_UP), Decimal(amount)
        )
        found_details.append((format(quantity.normalize(), "f"), amount))
    testcase.assertEqual(found_details, details)

    total = Decimal(found_totals["MntTotal"])
    exempt = Decimal(found_totals["MntExe"] or 0)
    net = Decimal(found_totals["MntNeto"] or 0)
    testcase.assertEqual(sum(Decimal(amount) for _qty, amount in details), total)
    testcase.assertEqual(
        net,
        ((total - exempt) / Decimal("1.19")).quantize(Decimal(1), ROUND_HALF_UP),
    )
    testcase.assertEqual(Decimal(found_totals["IVA"] or 0), total - exempt - net)
