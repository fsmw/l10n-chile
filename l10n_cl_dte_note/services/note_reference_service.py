# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import hashlib
import json
from decimal import Decimal

from odoo import _, fields
from odoo.exceptions import ValidationError

from .note_adjustment import NoteAdjustmentService
from .note_fiscal_components import NoteFiscalComponents


class NoteReferenceService:
    """Read fiscal evidence and compute the available adjustment capacity."""

    ROOT_DOCUMENT_CODES = frozenset({"33", "34", "39", "41"})
    ORDINARY_ENVIRONMENTS = frozenset({"demo", "certification", "production"})

    @classmethod
    def is_ordinary_environment(cls, target_document, company):
        """Ordinary notes stay in the SII mode of their source DTE."""
        return (
            target_document.sii_environment in cls.ORDINARY_ENVIRONMENTS
            and target_document.sii_environment == company.dte_sii_environment
        )

    def __init__(self, env=None):
        self.env = env

    def read_original_snapshot(self, document):
        """Return the unique immutable snapshot after checking its evidence chain."""
        document.ensure_one()
        events = document.event_ids.filtered(
            lambda event: event.event_code == "source_snapshot_recorded"
        )
        if len(events) != 1 or len(events.artifact_id) != 1:
            raise ValidationError(
                _("The referenced DTE has no unique source snapshot.")
            )
        artifact = events.artifact_id
        if artifact.document_id != document or artifact.role != "source_snapshot":
            raise ValidationError(_("The referenced DTE snapshot evidence is invalid."))
        artifact.action_verify_integrity()
        raw = base64.b64decode(artifact.content, validate=True)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != artifact.sha256 or digest != document.payload_digest:
            raise ValidationError(
                _("The referenced DTE snapshot digest does not match.")
            )
        try:
            snapshot = json.loads(raw.decode("UTF-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValidationError(
                _("The referenced DTE snapshot is unreadable.")
            ) from error
        required = {
            "document_code",
            "folio",
            "issue_date",
            "issuer",
            "receiver",
            "totals",
            "lines",
        }
        if not isinstance(snapshot, dict) or not required.issubset(snapshot):
            raise ValidationError(
                _("The referenced DTE snapshot has an unknown schema.")
            )
        if (
            str(snapshot["document_code"]) != document.document_code
            or int(snapshot["folio"]) != document.folio
        ):
            raise ValidationError(
                _("The fiscal snapshot identity differs from its DTE.")
            )
        return snapshot

    def _credit_reference_root(self, move, target):
        if target.document_code == "46":
            if (
                move.dte_note_operation != "cancel"
                or move.move_type != "in_refund"
                or target.source_move_id.move_type != "in_invoice"
                or move.reversed_entry_id != target.source_move_id
            ):
                raise ValidationError(
                    move.env._(
                        "Only a full cancellation is supported for a purchase invoice."
                    )
                )
            return target
        if (
            move.move_type != "out_refund"
            or move.reversed_entry_id != target.source_move_id
        ):
            raise ValidationError(
                _("A credit note must reverse the selected customer document.")
            )
        return target.note_root_document_id or target

    def validate_reference(self, move, target_document):
        """Enforce supported type pairs, accepted Demo state and accounting links."""
        move.ensure_one()
        target_document.ensure_one()
        code = str(move.l10n_latam_document_type_id.code or "")
        operation = move.dte_note_operation
        target_code = str(target_document.document_code)
        self.validate_single_reference(move)
        certification_root = self._validate_certification_reference(
            move, target_document, code, operation, target_code
        )
        if certification_root:
            return certification_root
        if (
            target_document.fiscal_state != "accepted"
            or target_document.preparation_state != "queued"
        ):
            raise ValidationError(_("Only an accepted DTE can be referenced."))
        if not self.is_ordinary_environment(target_document, move.company_id):
            raise ValidationError(
                _(
                    "The referenced DTE must be accepted in the company's "
                    "current Demo, Certification or Production mode."
                )
            )
        if target_document.company_id != move.company_id:
            raise ValidationError(
                _("The note and referenced DTE must belong to the same company.")
            )
        source_snapshot = self.read_original_snapshot(target_document)
        if (
            code == "61"
            and target_code in self.ROOT_DOCUMENT_CODES | {"46"}
            and operation in {"cancel", "return", "text", "amount"}
        ):
            root = self._credit_reference_root(move, target_document)
        elif (
            code == "56"
            and target_code in {"33", "34"}
            and operation in {"amount", "return", "text"}
        ):
            if (
                move.move_type != "out_invoice"
                or move.debit_origin_id != target_document.source_move_id
            ):
                raise ValidationError(
                    _("A debit note must be linked to the selected customer invoice.")
                )
            root = target_document.note_root_document_id or target_document
        elif code == "56" and target_code == "61" and operation == "cancel":
            purchase = target_document._is_purchase_cancellation_credit()
            if (
                move.move_type != ("in_invoice" if purchase else "out_invoice")
                or move.debit_origin_id != target_document.source_move_id
            ):
                raise ValidationError(
                    _(
                        "A debit cancellation must be linked to the selected "
                        "credit note."
                    )
                )
            root = target_document.note_root_document_id
            if not purchase and root.document_code not in self.ROOT_DOCUMENT_CODES:
                raise ValidationError(
                    _("The referenced credit note has no supported fiscal root.")
                )
        else:
            raise ValidationError(
                _("DTE type %(code)s cannot %(operation)s referenced type %(target)s.")
                % {
                    "code": code,
                    "operation": operation or "adjust",
                    "target": target_code,
                }
            )
        target_move = target_document.source_move_id
        if (
            not target_move
            or move.partner_id.commercial_partner_id
            != target_move.partner_id.commercial_partner_id
        ):
            raise ValidationError(
                _(
                    "The note recipient must match the fiscal recipient of the "
                    "referenced DTE."
                )
            )
        if move.invoice_date and fields.Date.to_date(
            move.invoice_date
        ) < fields.Date.to_date(source_snapshot["issue_date"]):
            raise ValidationError(_("The note date cannot precede its referenced DTE."))
        if target_document.note_target_document_id and code == "56":
            existing = self.env["l10n_cl.electronic.document"].search_count(
                [
                    ("note_target_document_id", "=", target_document.id),
                    ("source_move_id", "!=", move.id),
                    ("document_code", "=", "56"),
                    ("fiscal_state", "!=", "rejected"),
                ]
            )
            if existing:
                raise ValidationError(
                    _(
                        "This credit note already has a debit cancellation in "
                        "progress or accepted."
                    )
                )
        return root

    def _validate_certification_reference(
        self, move, target_document, code, operation, target_code
    ):
        """Allow signed references only inside their validated assigned-set run."""
        if "dte_certification_run_line_id" not in move._fields:
            return False
        run_line = move.dte_certification_run_line_id
        if not run_line:
            return False
        run_line = run_line.sudo().exists()
        if not run_line:
            raise ValidationError(_("The assigned-set reference context is invalid."))
        case = run_line.case_id
        run = run_line.run_id
        target_line = run.line_ids.filtered(
            lambda line: line.case_id.case_identifier == case.reference_case_identifier
        )
        expected_root_types = self.ROOT_DOCUMENT_CODES
        valid_pair = (
            (
                code == "61"
                and target_code in expected_root_types | {"56"}
                and operation in {"cancel", "return", "text", "amount"}
            )
            or (
                code == "56"
                and target_code in {"33", "34"}
                and operation in {"cancel", "return", "text", "amount"}
            )
            or (code == "56" and target_code == "61" and operation == "cancel")
        )
        accounting_link = (
            move.move_type == "out_refund"
            and move.reversed_entry_id == target_document.source_move_id
            if code == "61"
            else move.move_type == "out_invoice"
            and move.debit_origin_id == target_document.source_move_id
        )
        if (
            run_line.move_id != move
            or not run_line.selected
            or not case
            or case.document_code != code
            or case.note_operation != operation
            or len(target_line) != 1
            or not target_line.selected
            or target_line.sequence >= run_line.sequence
            or target_line.document_id != target_document
            or target_document.source_move_id != target_line.move_id
            or target_document.preparation_state != "signed"
            or target_document.sii_environment != "certification"
            or run.company_id.dte_sii_environment != "certification"
            or target_document.company_id != run.company_id
            or not valid_pair
            or not accounting_link
        ):
            raise ValidationError(
                _(
                    "A certification note must reference an earlier signed DTE "
                    "from the same assigned set."
                )
            )
        root = target_document.note_root_document_id or target_document
        if code == "56" and target_code == "61":
            if not target_document.note_root_document_id:
                # SET adapters retain note provenance in the run and signed
                # snapshots instead of the Demo document-chain fields.
                credit_move = target_document.source_move_id
                original = credit_move.dte_note_target_document_id
                if (
                    credit_move.dte_certification_run_line_id.id != target_line.id
                    or not original
                ):
                    raise ValidationError(
                        _("The referenced credit note has no supported fiscal root.")
                    )
                snapshot = self.read_original_snapshot(target_document)
                references = [
                    reference
                    for reference in snapshot.get("references", [])
                    if isinstance(reference, dict)
                    and reference.get("document_type") != "SET"
                ]
                if (
                    len(references) != 1
                    or str(references[0].get("document_type")) != original.document_code
                    or str(references[0].get("folio")) != str(original.folio)
                ):
                    raise ValidationError(
                        _("The referenced credit note has no supported fiscal root.")
                    )
                root = self.validate_reference(credit_move, original)
            if not root or root.document_code not in self.ROOT_DOCUMENT_CODES:
                raise ValidationError(
                    _("The referenced credit note has no supported fiscal root.")
                )
        return root

    def validate_single_reference(self, move):
        """Reject legacy imported reference rows beside the DTE note target."""
        if "l10n_cl_reference_ids" in move._fields and move.l10n_cl_reference_ids:
            raise ValidationError(
                _(
                    "DTE notes support one fiscal reference; remove the other "
                    "imported invoice references."
                )
            )
        return True

    def calculate_available_amounts(self, root_document):
        """Subtract reserved credits and restore accepted debit cancellations.

        Amounts are net of the original global discounts and include its SII
        additional taxes, per document, per tax code and per detail line.
        """
        root_document.ensure_one()
        original = self.read_original_snapshot(root_document)
        totals = self._snapshot_amounts(original)
        codes = self._snapshot_codes(original)
        lines = self._initial_line_amounts(original)
        notes = self.env["l10n_cl.electronic.document"].search(
            [
                ("note_root_document_id", "=", root_document.id),
            ],
            order="id",
        )
        by_id = {}
        for note in notes:
            if note.preparation_state != "queued":
                continue
            snap = self.read_original_snapshot(note)
            by_id[note.id] = snap
            if note.document_code == "61" and note.fiscal_state != "rejected":
                self._apply_snapshot(totals, codes, lines, snap, -1)
        for note in notes.filtered(
            lambda item: item.document_code == "56" and item.fiscal_state == "accepted"
        ):
            target = note.note_target_document_id
            if target and target.document_code == "61" and target.id in by_id:
                self._apply_snapshot(totals, codes, lines, by_id[target.id], 1)
        # Boletas with VAT-included details bound each line by its total only.
        bounded = (
            {"total", "quantity", "additional"}
            if NoteFiscalComponents.has_gross_details(original)
            else None
        )
        if (
            any(value < 0 for value in totals.values())
            or any(value < 0 for value in codes.values())
            or any(
                value < 0
                for values in lines.values()
                for key, value in values.items()
                if bounded is None or key in bounded
            )
        ):
            raise ValidationError(
                _("Existing DTE adjustments exceed the original fiscal amount.")
            )
        return {
            **{key: int(value) for key, value in totals.items()},
            "additional_taxes": {code: int(value) for code, value in codes.items()},
            "lines": {
                ordinal: {
                    **{
                        key: int(value)
                        for key, value in values.items()
                        if key != "quantity"
                    },
                    "quantity": format(values["quantity"].normalize(), "f"),
                }
                for ordinal, values in lines.items()
            },
        }

    def _apply_snapshot(self, totals, codes, lines, snapshot, sign):
        self._apply_amounts(totals, self._snapshot_amounts(snapshot), sign)
        for code, amount in self._snapshot_codes(snapshot).items():
            if code not in codes:
                raise ValidationError(
                    _("A note carries an additional SII tax absent from its root.")
                )
            codes[code] += amount * sign
        self._apply_line_effects(lines, snapshot, sign)

    def build_reference(self, move, target_document):
        """Build the single SII reference and its immutable provenance identifiers."""
        snapshot = self.read_original_snapshot(target_document)
        reason = (move.dte_note_reason or "").strip()
        if not reason or len(reason) > 90:
            raise ValidationError(
                _("Enter a DTE reference reason of 1 to 90 characters.")
            )
        code = {
            "cancel": "1",
            "text": "2",
            "return": "3",
            "amount": "3",
        }.get(move.dte_note_operation)
        if not code:
            raise ValidationError(_("Choose a valid DTE note operation."))
        return {
            "document_code": target_document.document_code,
            "folio": target_document.folio,
            "issue_date": snapshot["issue_date"],
            "reference_code": code,
            "reason": reason,
            "target_document_id": target_document.id,
            "root_document_id": target_document.note_root_document_id.id
            or target_document.id,
        }

    def _snapshot_amounts(self, snapshot):
        totals = snapshot["totals"]
        values = {
            key: Decimal(str(totals.get(key) or 0))
            for key in ("net", "exempt", "vat", "total")
        }
        values["additional"] = sum(self._snapshot_codes(snapshot).values(), Decimal(0))
        # Invoice and note snapshots use net + exempt + VAT + additional taxes;
        # boleta snapshots may omit the net VAT rate.
        if (
            values["net"] + values["exempt"] + values["vat"] + values["additional"]
            != values["total"]
        ):
            raise ValidationError(_("The fiscal snapshot totals do not reconcile."))
        return values

    def _snapshot_codes(self, snapshot):
        return {
            item["code"]: Decimal(item["amount"])
            for item in NoteAdjustmentService.additional_taxes(snapshot["totals"])
        }

    def _apply_amounts(self, target, values, sign):
        for key in target:
            target[key] += values[key] * sign

    def _initial_line_amounts(self, snapshot):
        """Allocate discounts and taxes with deterministic largest remainders."""
        return NoteFiscalComponents(self.env).original_lines(snapshot)

    def _apply_line_effects(self, available, snapshot, sign):
        for effect in snapshot.get("adjustment", {}).get("line_effects", []):
            ordinal = int(effect["origin_line_number"])
            if ordinal not in available:
                raise ValidationError(
                    _("A note effect references a missing original fiscal detail.")
                )
            target = available[ordinal]
            target["net"] += Decimal(str(effect.get("net") or 0)) * sign
            target["exempt"] += Decimal(str(effect.get("exempt_amount") or 0)) * sign
            target["vat"] += Decimal(str(effect.get("vat") or 0)) * sign
            target["total"] += Decimal(str(effect.get("total") or 0)) * sign
            target["quantity"] += Decimal(str(effect.get("quantity_delta") or 0)) * sign
            target["gross"] += Decimal(str(effect.get("subtotal") or 0)) * sign
            target["discount"] += Decimal(str(effect.get("discount") or 0)) * sign
            target["additional"] += (
                Decimal(str(effect.get("additional_tax") or 0)) * sign
            )
