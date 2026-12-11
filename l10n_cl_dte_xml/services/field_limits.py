# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Fit partner master data to the lengths the SII DTE schemas allow.

Odoo stores names, activities and addresses without a length limit, and the
snapshot keeps them in full. The SII schemas cap each field, so composers cut
the values when they write the XML, as the export and liquidation composers
already do. Values are cut before XML escaping: the schema counts characters,
not serialized bytes.
"""

# DTE_v10.xsd and BoletaDTE_v11.xsd: Emisor (RznSoc, GiroEmis, DirOrigen,
# CmnaOrigen, CiudadOrigen) and their boleta equivalents.
ISSUER_LIMITS = {
    "name": 100,
    "activity": 80,
    "address": 70,
    "commune": 20,
    "city": 20,
}
# Receptor (RznSocRecep, GiroRecep, DirRecep, CmnaRecep, CiudadRecep).
RECEIVER_LIMITS = {
    "name": 100,
    "activity": 40,
    "address": 70,
    "commune": 20,
    "city": 20,
}
# TED DD/RSR: the first 40 characters of the receiver legal name.
TED_RECEIVER_LIMITS = {"name": 40}


def fit_sii_text(value, size):
    """Return ``value`` cut to ``size`` characters, without trailing spaces."""
    if not isinstance(value, str):
        return value
    return value[:size].rstrip()


def _fit_partner(data, limits):
    fitted = dict(data)
    for key, size in limits.items():
        if key in fitted:
            fitted[key] = fit_sii_text(fitted[key], size)
    return fitted


def fit_issuer(data):
    """Return a copy of the snapshot issuer that fits the Emisor schema."""
    return _fit_partner(data, ISSUER_LIMITS)


def fit_receiver(data):
    """Return a copy of the snapshot receiver that fits the Receptor schema."""
    return _fit_partner(data, RECEIVER_LIMITS)


def fit_ted_receiver(data):
    """Return a copy of the snapshot receiver that fits the TED."""
    return _fit_partner(data, TED_RECEIVER_LIMITS)
