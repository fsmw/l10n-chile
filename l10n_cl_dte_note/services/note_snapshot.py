# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import hashlib
import json
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from odoo import fields
from odoo.exceptions import ValidationError

from odoo.addons.l10n_cl_dte_xml.services.invoice_snapshot import InvoiceSnapshotService

from .note_adjustment import NoteAdjustmentService
from .note_currency import is_foreign, peso_amount, peso_subtotal, peso_tax, peso_total
from .note_fiscal_components import NoteFiscalComponents
from .note_reference_service import NoteReferenceService


class NoteSnapshotService:
    """Freeze the adjustment, fiscal reference and source evidence before XML work."""

    SUPPORTED_DOCUMENT_CODES = frozenset({"61", "56"})

    def __init__(self, env=None):
        self.env = env

    def validate_note_source(self, move, document_code):
        """Validate role, source, arithmetic, note matrix and available amounts."""
        self.env = move.env
        move.ensure_one()
        document_code = str(document_code)
        if document_code not in self.SUPPORTED_DOCUMENT_CODES:
            raise ValidationError(
                move.env._("Only DTE note types 61 and 56 are supported.")
            )
        certification_line = self._certification_run_line(move, document_code)
        if (
            move.state != "posted" and not certification_line
        ) or move.l10n_latam_document_type_id.code != document_code:
            raise ValidationError(
                move.env._(
                    "Publish the accounting note with its selected DTE type "
                    "before issuing."
                )
            )
        certification_case = bool(certification_line)
        environment = move.company_id.dte_sii_environment
        if (
            environment not in NoteReferenceService.ORDINARY_ENVIRONMENTS
            and not certification_case
        ):
            raise ValidationError(
                move.env._(
                    "DTE notes require the Demo, Certification or Production mode."
                )
            )
        self._check_note_operator(move)
        reference_service = NoteReferenceService(move.env)
        target = move.dte_note_target_document_id
        root = reference_service.validate_reference(move, target)
        self._check_note_currency(move, root)
        reason = (move.dte_note_reason or "").strip()
        if not reason or len(reason) > 90:
            raise ValidationError(
                move.env._("Enter a reference reason of 1 to 90 characters.")
            )
        try:
            reason.encode("ISO-8859-1")
        except UnicodeEncodeError as error:
            raise ValidationError(
                move.env._("The DTE reference reason must use ISO-8859-1 characters.")
            ) from error
        if root.document_code == "46":
            return self._purchase_cancellation(move, target, root, reference_service)
        self._validate_caf(move, document_code)
        effects, amounts = self._move_effects(move)
        target_line = (
            self._certification_run_line(
                move.dte_note_target_document_id.source_move_id, "61"
            )
            if move.dte_note_target_document_id
            else False
        )
        text_cancel = bool(
            certification_case
            and document_code == "56"
            and move.dte_note_operation == "cancel"
            and target_line
            and target_line.snapshot.get("note_operation") == "text"
        )
        if (
            amounts["total"] <= 0
            and move.dte_note_operation != "text"
            and not text_cancel
        ):
            raise ValidationError(
                move.env._("A DTE note must have a positive fiscal amount.")
            )
        if move.dte_note_operation == "text" and amounts["total"] != 0:
            raise ValidationError(
                move.env._("A text correction must not change fiscal amounts.")
            )
        if move.dte_note_operation != "cancel" and len(effects) > 60:
            raise ValidationError(
                move.env._(
                    "A partial DTE note supports at most 60 detail lines; "
                    "split this adjustment into multiple notes."
                )
            )
        self._validate_adjustment(
            move,
            document_code,
            target,
            root,
            effects,
            amounts,
            reference_service,
        )
        return {
            "root": root,
            "effects": effects,
            "amounts": amounts,
            "certification": certification_case,
        }

    def _purchase_cancellation(self, move, target, root, references):
        """Mirror the accepted purchase, including taxes withheld by the buyer."""
        original = references.read_original_snapshot(target)
        if self.env["l10n_cl.electronic.document"].search_count(
            [
                ("note_target_document_id", "=", target.id),
                ("source_move_id", "!=", move.id),
                ("fiscal_state", "!=", "rejected"),
            ]
        ):
            raise ValidationError(
                move.env._("This purchase invoice already has a cancellation.")
            )
        bill = target.source_move_id

        def details(entry):
            return [
                (
                    line.name,
                    line.product_id,
                    line.product_uom_id,
                    line.quantity,
                    line.price_unit,
                    line.discount,
                    line.price_subtotal,
                    line.tax_ids,
                )
                for line in entry.invoice_line_ids
                if line.display_type == "product"
            ]

        def taxes(entry, sign):
            amounts = {}
            for line in entry.line_ids.filtered("tax_line_id"):
                tax = line.tax_line_id.id
                amounts[tax] = amounts.get(tax, 0) + sign * line.balance
            return amounts

        normalize = self.env["l10n_cl.caf.authorization"]._normalize_vat
        if (
            details(move) != details(bill)
            or taxes(move, -1) != taxes(bill, 1)
            or move.amount_total != int(original["totals"]["total"])
            or normalize(move.partner_id.commercial_partner_id.vat)
            != normalize(original["receiver"]["vat"])
            or move.dte_reference_ids
        ):
            raise ValidationError(
                move.env._(
                    "The cancellation must reverse every purchase line "
                    "and VAT retention."
                )
            )
        return {
            "root": root,
            "effects": original["lines"],
            "amounts": original["totals"],
            "certification": False,
        }

    def _validate_adjustment(
        self, move, document_code, target, root, effects, amounts, reference_service
    ):
        available = reference_service.calculate_available_amounts(root)
        if move.dte_note_operation == "text":
            return
        target_line = self._certification_run_line(target.source_move_id, "61")
        if (
            document_code == "56"
            and move.dte_note_operation == "cancel"
            and target.document_code == "61"
            and target_line
            and target_line.snapshot.get("note_operation") == "text"
            and amounts["total"] == 0
        ):
            return
        if document_code == "61":
            if move.dte_note_operation == "cancel":
                self._validate_full_credit_cancel(
                    target, root, effects, amounts, available, reference_service
                )
            else:
                self._validate_partial_credit(move, effects, amounts, available)
        elif move.dte_note_operation == "amount":
            if amounts["total"] <= 0:
                raise ValidationError(
                    move.env._("A debit note must increase the fiscal amount.")
                )
        elif move.dte_note_operation == "cancel":
            target_snapshot = reference_service.read_original_snapshot(target)
            if amounts != self._snapshot_totals(target_snapshot):
                raise ValidationError(
                    move.env._(
                        "Debit cancellation amounts must match the referenced "
                        "credit note."
                    )
                )
            self._assert_full_line_equivalence(effects, target_snapshot)

    def _validate_full_credit_cancel(
        self, target, root, effects, amounts, available, reference_service
    ):
        root_totals = self._snapshot_totals(
            reference_service.read_original_snapshot(root)
        )
        if not self._is_untouched(root_totals, available):
            raise ValidationError(
                target.env._(
                    "A full cancellation is unavailable after another "
                    "effective adjustment; create a credit for the remaining "
                    "amount."
                )
            )
        target_snapshot = reference_service.read_original_snapshot(target)
        if amounts != self._snapshot_totals(target_snapshot):
            raise ValidationError(
                target.env._(
                    "Full cancellation amounts must match the complete referenced DTE."
                )
            )
        self._assert_full_line_equivalence(effects, target_snapshot)

    @staticmethod
    def _is_untouched(root_totals, available):
        """Whether no effective adjustment consumed any root capacity."""
        for key, value in root_totals.items():
            if key == "additional_taxes":
                if any(
                    available["additional_taxes"].get(item["code"]) != item["amount"]
                    for item in value
                ):
                    return False
            elif available[key] != value:
                return False
        return True

    def _validate_partial_credit(self, move, effects, amounts, available):
        self._check_within(amounts, available)
        for effect in effects:
            line_available = available["lines"].get(effect["origin_line_number"])
            if not line_available or any(
                int(effect.get(key) or 0) > line_available.get(component, 0)
                for key, component in (
                    ("net", "net"),
                    ("exempt_amount", "exempt"),
                    ("vat", "vat"),
                    ("total", "total"),
                    ("subtotal", "gross"),
                    ("discount", "discount"),
                    ("additional_tax", "additional"),
                )
                if key in effect
            ):
                raise ValidationError(
                    move.env._(
                        "The note exceeds the available amount for an "
                        "original detail line."
                    )
                )
            if move.dte_note_operation == "return" and Decimal(
                str(effect["quantity_delta"])
            ) > Decimal(str(line_available["quantity"])):
                raise ValidationError(
                    move.env._(
                        "The returned quantity exceeds the remaining original quantity."
                    )
                )

    def capture_note(self, move, caf, folio_number, document_code):
        """Capture a schema-v1 snapshot from posted accounting amounts."""
        result = self.validate_note_source(move, document_code)
        target = move.dte_note_target_document_id
        reference_service = NoteReferenceService(move.env)
        source = reference_service.read_original_snapshot(target)
        reference = reference_service.build_reference(move, target)
        company = move.company_id
        issuer_snapshot = source["issuer"]
        current_issuer = InvoiceSnapshotService()._partner_snapshot(
            company.partner_id,
            activity=company.l10n_cl_activity_description,
            activity_code=company.dte_sii_activity_code,
        )
        normalize_vat = move.env["l10n_cl.caf.authorization"]._normalize_vat
        if normalize_vat(current_issuer["vat"]) != normalize_vat(
            issuer_snapshot["vat"]
        ):
            raise ValidationError(
                move.env._("The company RUT no longer matches the original DTE.")
            )
        lines = result["effects"]
        code = str(document_code)
        if len(lines) > 60:
            raise ValidationError(move.env._("A DTE note supports at most 60 details."))
        now = datetime.now(ZoneInfo("America/Santiago")).strftime("%Y-%m-%dT%H:%M:%S")
        amounts = result["amounts"]
        totals = (
            amounts
            if result["root"].document_code == "46"
            else self._format_totals(amounts)
        )
        global_discounts = self._note_global_discounts(move, source)
        adjustment_effect = (
            "restore_credit"
            if code == "56" and move.dte_note_operation == "cancel"
            else ("credit" if code == "61" else "debit")
        )
        return {
            "snapshot_schema": "l10n_cl_dte_note/1",
            "document_code": code,
            "folio": int(folio_number),
            "issue_date": fields.Date.to_date(move.invoice_date).isoformat(),
            "document_timestamp": now,
            "ted_timestamp": now,
            "company_id": company.id,
            "sii_environment": (
                "certification"
                if result["certification"]
                else move.company_id.dte_sii_environment
            ),
            "issuer": issuer_snapshot,
            "receiver": source["receiver"],
            "totals": totals,
            "lines": lines,
            "reference": reference,
            "provenance": {
                "target_document_id": target.id,
                "target_move_id": target.source_move_id.id,
                "target_snapshot_digest": target.payload_digest,
                "root_document_id": result["root"].id,
                "operation": move.dte_note_operation,
            },
            "adjustment": {
                "effect": adjustment_effect,
                "amounts": totals,
                "line_effects": result["effects"],
                "target_note_id": target.id
                if adjustment_effect == "restore_credit"
                else None,
                "serialization_mode": "detail",
            },
        } | ({"global_discounts": global_discounts} if global_discounts else {})

    def _note_global_discounts(self, move, source):
        """Return the DscRcgGlobal rows of the note.

        A full cancellation reproduces the referenced rows verbatim; any other
        note serializes its own accounting discount lines, whose amounts
        ``_apply_global_discounts`` already reconciled with the allocation rule.
        """
        if not source.get("global_discounts") or self._zero_amount_certification(move):
            return []
        if move.dte_note_operation == "cancel":
            return deepcopy(source["global_discounts"])
        components = NoteFiscalComponents(move.env)
        return components.discount_line_values(components.discount_lines(move, source))

    def _validate_caf(self, move, document_code):
        caf = move._select_dte_caf(move.company_id.dte_sii_environment, document_code)
        caf._check_caf_integrity()

    def _move_effects(self, move):
        self.env = move.env
        if self._zero_amount_certification(move):
            return [], {"net": 0, "exempt": 0, "vat": 0, "total": 0}
        lines = move.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        if not lines:
            raise ValidationError(
                move.env._("A DTE note needs at least one product line.")
            )
        source_snapshot = NoteReferenceService(move.env).read_original_snapshot(
            move.dte_note_target_document_id
        )
        original_lines = (
            source_snapshot.get("adjustment", {}).get("line_effects")
            or source_snapshot["lines"]
        )
        lines_by_number = {
            int(item.get("origin_line_number", index)): item
            for index, item in enumerate(original_lines, start=1)
        }
        components = NoteFiscalComponents(move.env)
        discount_lines = components.discount_lines(move, source_snapshot)
        rates = components.source_rates(source_snapshot)
        seen_ordinals = set()
        source_lines = self._source_detail_lines(move, source_snapshot)
        result = [
            self._line_effect(
                move, line, lines_by_number, rates, seen_ordinals, source_lines
            )
            for line in lines - discount_lines
        ]
        self._apply_global_discounts(move, result, discount_lines, source_snapshot)
        additional = self._apply_additional_taxes(move, result, rates)
        tax_total = self._integer(peso_tax(move), move.env._("tax amount"))
        additional_total = sum(item["amount"] for item in additional)
        vat = NoteAdjustmentService(move.env).allocate_vat(
            tax_total - additional_total, result, weight_key="net"
        )
        for item in result:
            if not item["exempt"]:
                item["vat"] = vat[item["origin_line_number"]]
                item["total"] = (
                    item["net"] + item["vat"] + item.get("additional_tax", 0)
                )
        return result, self._note_amounts(move, result, additional)

    def _zero_amount_certification(self, move):
        """Certification text corrections and their cancellations carry no amount."""
        run_line = (
            move.dte_certification_run_line_id
            if "dte_certification_run_line_id" in move._fields
            else False
        )
        target_line = (
            self._certification_run_line(
                move.dte_note_target_document_id.source_move_id, "61"
            )
            if move.dte_note_target_document_id
            else False
        )
        return bool(
            run_line
            and (
                move.dte_note_operation == "text"
                or (
                    move.dte_note_operation == "cancel"
                    and target_line
                    and target_line.snapshot.get("note_operation") == "text"
                )
            )
        )

    def _line_effect(
        self, move, line, lines_by_number, rates, seen_ordinals, source_lines=None
    ):
        """Validate one note detail against its original line and describe it."""
        ordinal = line.dte_note_origin_line_number
        if ordinal < 1 or ordinal not in lines_by_number:
            raise ValidationError(
                move.env._(
                    "A note line cannot be matched to its original fiscal detail."
                )
            )
        if ordinal in seen_ordinals:
            raise ValidationError(
                move.env._("Use one accounting detail for each original DTE line.")
            )
        seen_ordinals.add(ordinal)
        subtotal = self._integer(peso_subtotal(line), move.env._("line amount"))
        if subtotal <= 0:
            raise ValidationError(move.env._("Note detail amounts must be positive."))
        original = lines_by_number[ordinal]
        source_line = (source_lines or {}).get(ordinal)
        self._check_line_operation(move, line, original, source_line)
        is_exempt = bool(original.get("exempt"))
        code = NoteFiscalComponents(move.env).line_additional_code(
            line, original, rates
        )
        line_vat = self._integer(
            peso_amount(move, line.price_total - line.price_subtotal),
            move.env._("line VAT"),
        )
        if is_exempt and line_vat:
            raise ValidationError(move.env._("An exempt note line cannot include VAT."))
        effect = {
            "origin_line_number": ordinal,
            "uom": original.get("uom"),
            "name": (original.get("name") or "")[:80],
            "description": (line.name or original.get("description") or "")[:1000],
            "quantity": format(Decimal(str(line.quantity)).normalize(), "f"),
            "unit_price": self._peso_unit_price(
                move, line, original, source_line, subtotal
            ),
            "discount_percent": format(Decimal(str(line.discount)).normalize(), "f")
            if line.discount
            else None,
            "subtotal": str(int(subtotal)),
            "exempt": is_exempt,
            "net": int(0 if is_exempt else subtotal),
            "exempt_amount": int(subtotal if is_exempt else 0),
            "vat": int(line_vat),
            "total": int(subtotal + line_vat),
            "quantity_delta": "0"
            if move.dte_note_operation == "amount"
            else format(Decimal(str(line.quantity)).normalize(), "f"),
        }
        if code:
            effect["additional_tax_code"] = code
        return effect

    def _check_line_operation(self, move, line, original, source_line=None):
        original_quantity = Decimal(str(original.get("quantity") or "0"))
        quantity = Decimal(str(line.quantity))
        unit_price = Decimal(str(line.price_unit))
        original_unit_price = Decimal(str(original.get("unit_price") or "0"))
        if not self._priced_as_issued(move, line):
            # The snapshot holds net peso prices; compare the entered prices.
            original_unit_price = (
                Decimal(str(source_line.price_unit)) if source_line else None
            )
        discount = Decimal(str(line.discount or 0))
        original_discount = Decimal(str(original.get("discount_percent") or 0))
        if move.dte_note_operation == "return" and (
            quantity > original_quantity
            or unit_price != original_unit_price
            or discount != original_discount
        ):
            raise ValidationError(
                move.env._(
                    "A goods return must use the original unit price and "
                    "discount and cannot exceed the original quantity."
                )
            )
        if move.dte_note_operation == "amount" and quantity != original_quantity:
            raise ValidationError(
                move.env._("An amount correction cannot change the original quantity.")
            )

    def _check_note_currency(self, move, root):
        """A note in another currency uses the currency and rate of its root."""
        if not is_foreign(move):
            return
        root_move = root.source_move_id
        if (
            not (move.currency_id.l10n_cl_short_name or "").strip()
            or root_move.currency_id != move.currency_id
            or move.invoice_currency_rate != root_move.invoice_currency_rate
        ):
            raise ValidationError(
                move.env._(
                    "A DTE note in %(currency)s must use the currency and the "
                    "exchange rate of the referenced invoice."
                )
                % {"currency": move.currency_id.name}
            )

    @staticmethod
    def _source_detail_lines(move, source_snapshot):
        """Return the referenced document's detail lines by DTE ordinal."""
        source = move.dte_note_target_document_id.source_move_id
        lines = source.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        if any(lines.mapped("dte_note_origin_line_number")):
            return {
                line.dte_note_origin_line_number: line
                for line in lines
                if line.dte_note_origin_line_number
            }
        if source_snapshot.get("global_discounts"):
            lines = lines.filtered(lambda line: line.price_subtotal >= 0)
        return dict(enumerate(lines, start=1))

    @staticmethod
    def _priced_as_issued(move, line):
        """Whether the detail's entered price is its net peso PrcItem."""
        return not is_foreign(move) and not InvoiceSnapshotService.price_includes_tax(
            line
        )

    @classmethod
    def _peso_unit_price(cls, move, line, original, source_line, subtotal):
        """Net peso unit price (PrcItem) of a note detail.

        A detail in another currency or with taxes included that keeps the
        referenced price and discount keeps the issued unit price; any other
        derives it from its net peso amount as the invoice does.
        """
        if cls._priced_as_issued(move, line):
            return format(Decimal(str(line.price_unit)).normalize(), "f")
        if (
            source_line
            and original.get("unit_price")
            and Decimal(str(line.price_unit)) == Decimal(str(source_line.price_unit))
            and Decimal(str(line.discount or 0))
            == Decimal(str(original.get("discount_percent") or 0))
        ):
            return original["unit_price"]
        return InvoiceSnapshotService().peso_unit_price(
            subtotal, line.quantity, line.discount
        )

    def _apply_global_discounts(self, move, effects, discount_lines, snapshot):
        """Allocate the referenced global discounts to the note details."""
        if not snapshot.get("global_discounts"):
            return
        components = NoteFiscalComponents(move.env)
        rows = components.discount_line_values(discount_lines)
        shares = self._note_discount_shares(move, effects, snapshot, rows)
        expected = {False: 0, True: 0}
        for effect in effects:
            share = shares[effect["origin_line_number"]]
            effect["discount"] = share
            effect["exempt_amount" if effect["exempt"] else "net"] -= share
            effect["total"] -= share
            expected[effect["exempt"]] += share
        actual = {False: 0, True: 0}
        for row in rows:
            actual[row["exempt"]] += int(row["value"])
        if actual != expected:
            raise ValidationError(
                move.env._(
                    "The note global discount lines must total %(taxable)s CLP "
                    "on taxable details and %(exempt)s CLP on exempt details."
                )
                % {"taxable": expected[False], "exempt": expected[True]}
            )

    def _note_discount_shares(self, move, effects, snapshot, rows):
        components = NoteFiscalComponents(move.env)
        if move.dte_note_operation == "cancel":
            shares = components.target_line_discounts(snapshot)
            return {
                effect["origin_line_number"]: shares.get(
                    effect["origin_line_number"], 0
                )
                for effect in effects
            }
        if move.l10n_latam_document_type_id.code != "61":
            if rows:
                raise ValidationError(
                    move.env._(
                        "A debit note that increases amounts cannot carry a "
                        "global discount."
                    )
                )
            return {effect["origin_line_number"]: 0 for effect in effects}
        target = move.dte_note_target_document_id
        available = NoteReferenceService(move.env).calculate_available_amounts(
            target.note_root_document_id or target
        )
        shares = {}
        for effect in effects:
            remaining = available["lines"].get(effect["origin_line_number"])
            amount = int(effect["subtotal"])
            if not remaining or amount > remaining["gross"]:
                raise ValidationError(
                    move.env._(
                        "The note exceeds the available amount for an "
                        "original detail line."
                    )
                )
            shares[effect["origin_line_number"]] = components.partial_discount(
                amount, remaining["gross"], remaining["discount"]
            )
        return shares

    def _apply_additional_taxes(self, move, effects, rates):
        """Split the note's posted additional taxes among its details."""
        components = NoteFiscalComponents(move.env)
        additional = components.move_additional_taxes(move, rates)
        if not additional:
            return additional
        shares = components.allocate_additional(
            additional,
            {
                effect["origin_line_number"]: (
                    effect.get("additional_tax_code"),
                    Decimal(effect["subtotal"]),
                )
                for effect in effects
            },
        )
        for effect in effects:
            if effect.get("additional_tax_code"):
                effect["additional_tax"] = shares[effect["origin_line_number"]]
        return additional

    def _note_amounts(self, move, effects, additional):
        """Return the note totals and check them against the posted entry."""
        net = sum(effect["net"] for effect in effects)
        exempt = sum(effect["exempt_amount"] for effect in effects)
        vat = sum(effect["vat"] for effect in effects if not effect["exempt"])
        additional_total = sum(item["amount"] for item in additional)
        amount_values = {
            "net": int(net),
            "exempt": int(exempt),
            "vat": int(vat),
            "total": int(net + exempt + vat + additional_total),
        }
        if additional:
            amount_values["additional"] = int(additional_total)
            amount_values["additional_taxes"] = additional
        if amount_values["total"] != self._integer(
            peso_total(move), move.env._("total amount")
        ) or vat + additional_total != self._integer(
            peso_tax(move), move.env._("tax amount")
        ):
            raise ValidationError(
                move.env._(
                    "The note detail amounts do not reconcile with the posted "
                    "accounting total."
                )
            )
        return amount_values

    @staticmethod
    def _certification_run_line(move, document_code):
        if "dte_certification_run_line_id" not in move._fields:
            return False
        line = move.dte_certification_run_line_id
        if not line:
            return False
        if (
            line.move_id != move
            or line.generation_state != "generated"
            or line.document_code != str(document_code)
            or line.source_digest != line.run_id.set_digest
            or line.snapshot_digest
            != hashlib.sha256(
                json.dumps(
                    line.snapshot,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            or line.move_digest != line._digest_move(move)
            or line.run_id.company_id != move.company_id
            or move.company_id.dte_sii_environment != "certification"
        ):
            return False
        return line

    def _allocate_vat(self, vat_total, lines):
        return NoteAdjustmentService(self.env).allocate_vat(vat_total, lines)

    def _snapshot_totals(self, snapshot):
        return NoteAdjustmentService(self.env).snapshot_totals(snapshot)

    def _assert_full_line_equivalence(self, effects, snapshot):
        source_lines = (
            snapshot.get("adjustment", {}).get("line_effects") or snapshot["lines"]
        )
        source_by_number = {
            int(line.get("origin_line_number", index)): line
            for index, line in enumerate(source_lines, start=1)
        }
        if len(effects) != len(source_by_number):
            raise ValidationError(
                self.env._(
                    "A cancellation must reverse every referenced fiscal detail."
                )
            )
        for effect in effects:
            source = source_by_number.get(effect["origin_line_number"])
            if not source or (
                int(source.get("subtotal") or source.get("total") or 0)
                != int(effect["subtotal"])
                or Decimal(str(source.get("quantity") or 0))
                != Decimal(str(effect["quantity"]))
                or bool(source.get("exempt")) != bool(effect["exempt"])
                or (source.get("additional_tax_code") or None)
                != (effect.get("additional_tax_code") or None)
            ):
                raise ValidationError(
                    self.env._(
                        "A cancellation must preserve every referenced detail "
                        "amount and quantity."
                    )
                )

    def _format_totals(self, values):
        return NoteAdjustmentService(self.env).format_totals(values)

    def _check_within(self, amounts, available):
        for key in ("net", "exempt", "vat", "total", "additional"):
            if key in amounts and amounts[key] > available.get(key, 0):
                raise ValidationError(
                    self.env._("The note exceeds the available %(component)s amount.")
                    % {"component": key}
                )
        for item in amounts.get("additional_taxes") or []:
            if item["amount"] > available["additional_taxes"].get(item["code"], 0):
                raise ValidationError(
                    self.env._(
                        "The note exceeds the available additional SII tax "
                        "%(code)s amount."
                    )
                    % {"code": item["code"]}
                )

    def _integer(self, value, label):
        return NoteAdjustmentService(self.env).integer(value, label)

    def _check_note_operator(self, move):
        if not move.env.user.has_group("l10n_cl_dte_core.group_dte_manager"):
            from odoo.exceptions import AccessError

            raise AccessError(
                move.env._("Only a DTE manager can issue credit or debit notes.")
            )
