# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import date

from odoo import _, api, models

# TipoDespacho and CodRef values accepted by DTE_v10.xsd.
DISPATCH_TYPES = frozenset({"1", "2", "3"})
REFERENCE_CODES = frozenset({"1", "2", "3"})
MAX_REFERENCES = 40
DOCUMENT_TYPE_MAX_LENGTH = 3
FOLIO_MAX_LENGTH = 18
REASON_MAX_LENGTH = 90
# FchRef range from the SII Formato DTE.
REFERENCE_DATE_MIN = date(2002, 8, 1)
REFERENCE_DATE_MAX = date(2050, 12, 31)


class DteDispatchValidator(models.AbstractModel):
    _name = "l10n_cl.dte.dispatch.validator"
    _description = "DTE 52 local validator"

    @api.model
    def validate(self, dispatch):
        """Return the list of local errors of a dispatch; an empty list is valid.

        These are local rules only. XSD, TED and signature checks belong to the
        composition step, not to this validator.
        """
        errors = []
        if dispatch.dispatch_type_code not in DISPATCH_TYPES:
            errors.append(_("The dispatch type must be 1, 2 or 3."))
        if not dispatch.line_ids:
            errors.append(_("Add at least one line."))
        for line in dispatch.line_ids:
            errors.extend(self._validate_line(line))
        if (
            dispatch.departure_at
            and dispatch.arrival_at
            and dispatch.arrival_at < dispatch.departure_at
        ):
            errors.append(_("The arrival cannot be before the departure."))
        errors.extend(self._validate_references(dispatch.reference_ids))
        return errors

    @api.model
    def _validate_references(self, references):
        """Check each reference against the SII Referencia rules.

        A reference SII would reject blocks the review; nothing is dropped.
        """
        if len(references) > MAX_REFERENCES:
            return [_("A dispatch guide supports at most 40 references.")]
        errors = []
        for number, values in enumerate(references._dte_values(), start=1):
            errors.extend(self._validate_reference(number, values))
        return errors

    @api.model
    def _validate_reference(self, number, values):
        errors = []
        if not 1 <= len(values["document_type"]) <= DOCUMENT_TYPE_MAX_LENGTH:
            errors.append(
                _("Reference %s: the document type needs 1 to 3 characters.", number)
            )
        if not 1 <= len(values["folio"]) <= FOLIO_MAX_LENGTH:
            errors.append(
                _("Reference %s: the folio needs 1 to 18 characters.", number)
            )
        reference_date = values["date"] and date.fromisoformat(values["date"])
        if not (
            reference_date
            and REFERENCE_DATE_MIN <= reference_date <= REFERENCE_DATE_MAX
        ):
            errors.append(
                _(
                    "Reference %s: enter a date between 2002-08-01 and 2050-12-31.",
                    number,
                )
            )
        code = values.get("reference_code")
        if code and code not in REFERENCE_CODES:
            errors.append(
                _("Reference %s: the reference code must be 1, 2 or 3.", number)
            )
        if len(values.get("reason", "")) > REASON_MAX_LENGTH:
            errors.append(
                _("Reference %s: the reason cannot exceed 90 characters.", number)
            )
        return errors

    @api.model
    def _validate_line(self, line):
        errors = []
        if line.quantity <= 0:
            errors.append(
                _("Line %s: the quantity must be positive.", line.description)
            )
        if line.unit_price < 0:
            errors.append(
                _("Line %s: the unit price cannot be negative.", line.description)
            )
        if line.tax_category == "taxable" and line.unit_price <= 0:
            errors.append(
                _("Line %s: a taxable line needs a unit price.", line.description)
            )
        return errors
