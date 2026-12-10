# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

"""Peso amounts of a DTE note.

A DTE is always issued in pesos. An invoice in another currency is issued
from the company-currency side of its entry, and so are its notes: they keep
the invoice currency and exchange rate, and their fiscal amounts come from
the company-currency side. Peso notes keep reading their usual amounts.
"""


def is_foreign(move):
    """Whether the note is kept in a currency other than the company's."""
    return move.currency_id != move.company_id.currency_id


def peso_subtotal(line):
    """Line subtotal in pesos, with the sign of the document subtotal."""
    if not is_foreign(line.move_id):
        return line.price_subtotal
    amount = abs(line.balance)
    return amount if line.price_subtotal >= 0 else -amount


def peso_amount(move, amount):
    """Convert a document amount of ``move`` to pesos at its invoice rate."""
    if not is_foreign(move):
        return amount
    return move.company_id.currency_id.round(amount / move.invoice_currency_rate)


def peso_total(move):
    return abs(move.amount_total_signed) if is_foreign(move) else move.amount_total


def peso_tax(move):
    return abs(move.amount_tax_signed) if is_foreign(move) else move.amount_tax
