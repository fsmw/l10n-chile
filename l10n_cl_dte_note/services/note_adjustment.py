# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from decimal import ROUND_HALF_UP, Decimal

from odoo.exceptions import ValidationError

# PrcItem is Dec5Type in the SII schema: at most six decimals.
UNIT_PRICE_QUANTUM = Decimal("0.000001")


class NoteAdjustmentService:
    """Canonical arithmetic shared by accounting and direct POS credit notes."""

    def __init__(self, env):
        self.env = env

    @staticmethod
    def allocate(total, weights):
        """Split an integer CLP amount by largest remainder, ordinal tie-break.

        ``weights`` maps an ordinal to its non-negative base; ordinals with a
        zero base receive nothing.
        """
        total = int(total)
        result = {ordinal: 0 for ordinal in weights}
        base = sum((Decimal(str(weight)) for weight in weights.values()), Decimal(0))
        if not base or not total:
            return result
        exact_values = []
        assigned = 0
        for ordinal, weight in weights.items():
            exact = Decimal(total) * Decimal(str(weight)) / base
            floor = int(exact.to_integral_value(rounding="ROUND_FLOOR"))
            result[ordinal] = floor
            assigned += floor
            exact_values.append((exact - floor, ordinal))
        for _remainder, ordinal in sorted(
            exact_values, key=lambda item: (-item[0], item[1])
        )[: total - assigned]:
            result[ordinal] += 1
        return result

    def gross_effects(self, effects, grosses, vat_total):
        """Return the effects rebuilt from their VAT-included amounts.

        ``grosses`` maps each origin line number to its VAT-included credit.
        The note VAT is split among the taxable details by largest remainder
        of those amounts, and each detail amount is its VAT-included amount
        minus its VAT. The details then add up to the note net, and each unit
        price (six decimals) times its quantity gives its amount.
        """
        vat = self.allocate(
            vat_total,
            {
                effect["origin_line_number"]: grosses[effect["origin_line_number"]]
                for effect in effects
                if not effect["exempt"]
            },
        )
        result = []
        for effect in effects:
            ordinal = effect["origin_line_number"]
            gross = int(grosses[ordinal])
            line_vat = 0 if effect["exempt"] else vat[ordinal]
            amount = gross - line_vat
            quantity = Decimal(str(effect["quantity"]))
            factor = Decimal(1) - Decimal(
                str(effect.get("discount_percent") or 0)
            ) / Decimal(100)
            unit_price = (
                Decimal(amount) / quantity / factor if quantity and factor else 0
            )
            rebuilt = {
                key: value
                for key, value in effect.items()
                if key not in {"gross_subtotal", "gross_unit_price"}
            }
            rebuilt.update(
                unit_price=format(
                    Decimal(unit_price)
                    .quantize(UNIT_PRICE_QUANTUM, ROUND_HALF_UP)
                    .normalize(),
                    "f",
                ),
                subtotal=str(amount),
                net=0 if effect["exempt"] else amount,
                exempt_amount=amount if effect["exempt"] else 0,
                vat=line_vat,
                total=gross,
            )
            result.append(rebuilt)
        return result

    def allocate_vat(self, vat_total, lines, weight_key="subtotal"):
        """Distribute integer CLP tax by largest remainder and ordinal tie-break."""
        result = {line["origin_line_number"]: 0 for line in lines}
        if not vat_total:
            return result
        result.update(
            self.allocate(
                vat_total,
                {
                    line["origin_line_number"]: Decimal(str(line[weight_key]))
                    for line in lines
                    if not line["exempt"]
                },
            )
        )
        return result

    def summary_lines(self, details):
        groups = []
        for exempt in (False, True):
            selected = [line for line in details if line["exempt"] == exempt]
            if not selected:
                continue
            total = sum(int(line["subtotal"]) for line in selected)
            groups.append(
                {
                    "origin_line_numbers": [
                        line["origin_line_number"] for line in selected
                    ],
                    "name": self.env._("Exempt reversal")
                    if exempt
                    else self.env._("Taxable reversal"),
                    "description": self.env._(
                        "Full cancellation of referenced document"
                    ),
                    "quantity": "1",
                    "uom": "UN",
                    "unit_price": str(total),
                    "discount_percent": None,
                    "subtotal": str(total),
                    "exempt": exempt,
                }
            )
        return groups

    def snapshot_totals(self, snapshot):
        """Return the comparable integer totals, with additional SII taxes."""
        totals = snapshot["totals"]
        result = {
            key: int(Decimal(str(totals.get(key) or 0)))
            for key in ("net", "exempt", "vat", "total")
        }
        additional = self.additional_taxes(totals)
        if additional:
            result["additional"] = sum(item["amount"] for item in additional)
            result["additional_taxes"] = additional
        return result

    @staticmethod
    def additional_taxes(totals):
        """Normalize ``totals.additional_taxes`` to sorted integer entries."""
        return sorted(
            (
                {
                    "code": str(item["code"]),
                    "rate": format(Decimal(str(item["rate"])).normalize(), "f"),
                    "amount": int(Decimal(str(item["amount"]))),
                }
                for item in totals.get("additional_taxes") or []
            ),
            key=lambda item: int(item["code"]),
        )

    def format_totals(self, values):
        result = {
            key: str(int(values[key])) if values[key] else None
            for key in ("net", "exempt", "vat", "total")
        }
        result["vat_rate"] = "19" if values["net"] else None
        if values.get("additional_taxes"):
            result["additional_taxes"] = [
                {**item, "amount": str(int(item["amount"]))}
                for item in values["additional_taxes"]
            ]
        return result

    def integer(self, value, label):
        amount = Decimal(str(value))
        if amount != amount.to_integral_value():
            raise ValidationError(
                self.env._("CLP %(label)s must be an integer.") % {"label": label}
            )
        return int(amount)
